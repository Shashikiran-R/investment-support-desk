from __future__ import annotations

import copy
from datetime import date
import io
import json
import logging
from typing import Any
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, delete, select, text

from app.config import Settings, get_settings
from app.db.models import DraftRevision, InvestorQuestion, QuestionTopicEvent, ReplyDraft
from app.db.session import get_async_session_factory, normalize_sync_db_url
from app.llm.model_router import ModelRouter
from app.loops.base import CorpusRefreshedEvent, SharedServices, TopicSpikeEvent
from app.loops.registry import EventBus, LoopRegistry
from app.loops.response_loop import (
    AgenticRAGAgent,
    FLAG_ADVICE_REQUEST,
    FLAG_COMPARISON_REQUEST,
    FLAG_NOT_COVERED_FALLBACK,
    FLAG_RETURN_CALC_REQUEST,
    FuzzyEntityDictionary,
    InMemoryResponseStore,
    OrchestratorAgent,
    ResponseLoop,
    ResponseLoopService,
    ReviewerAgent,
    check_numeric_entailment,
)
from app.main import create_app
from app.rag.retriever import CanonicalExplainerHit, CitationMetadata
from app.rag.validators import count_sentences
from app.security.log_sanitizer import ZeroPIILogFilter
from app.security.pii_firewall import PIIFirewall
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


def _build_isolated_test_app() -> tuple[Any, ResponseLoopService, EventBus]:
    """Builds a fresh FastAPI instance backed by an isolated non-networked unit-test runtime."""
    test_settings = Settings(
        DATABASE_URL="postgresql+asyncpg://offline:offline@127.0.0.1:1/offline_db",
        DATABASE_SYNC_URL="postgresql+psycopg://offline:offline@127.0.0.1:1/offline_db",
        MODEL_ROUTING_PROFILE="local_ollama",
        OLLAMA_BASE_URL="http://127.0.0.1:1",
    )
    app = create_app()
    fw = PIIFirewall()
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
    service = ResponseLoopService(registry, memory_store=InMemoryResponseStore())

    app.state.loop_registry = registry
    app.state.shared_services = deps
    app.state.response_loop_service = service
    return app, service, bus


# ==============================================================================
# 1. Orchestrator Agent: Stage 0 Fuzzy Dictionary, Pre-Filters & Stage 1 LLM
# ==============================================================================
async def test_orchestrator_stage0_fuzzy_dictionary_and_zero_token_prefilters() -> None:
    dictionary = FuzzyEntityDictionary()

    # Exact & alias lookup across MFs and Stocks (properly disambiguating HDFC Bank vs HDFC Mid-Cap)
    e_mf = dictionary.lookup("What is the TER of HDFC Mid-Cap Opportunities Fund?")
    assert len(e_mf) == 1
    assert e_mf[0].asset_type == "MUTUAL_FUND"
    assert e_mf[0].slug == "hdfc-mid-cap"

    e_stk = dictionary.lookup("What is the ISIN and sector of HDFC Bank?")
    assert len(e_stk) == 1
    assert e_stk[0].asset_type == "STOCK"
    assert e_stk[0].slug == "hdfc-bank"

    # Contextual AMC inheritance ("HDFC Mid-cap or Small-cap")
    e_both = dictionary.lookup("Which fund is better: HDFC Mid-cap or Small-cap?")
    assert [e.slug for e in e_both] == ["hdfc-mid-cap", "hdfc-small-cap"]

    # Minor typo fuzzy resolution at 0 tokens (when no exact alias matches)
    e_typo = dictionary.lookup("What is the exit load of hdfc midcp opportunites?")
    assert len(e_typo) == 1
    assert e_typo[0].slug == "hdfc-mid-cap"
    assert e_typo[0].match_method == "fuzzy"

    # Stage 0 zero-token refusal & OOS pre-filters
    orch = OrchestratorAgent(enable_stage1_llm=False)

    advice_dec = await orch.classify("Should I invest Rs 50,000 in HDFC Flexi Cap right now?", log_topic_event=False)
    assert advice_dec.intent == "ADVICE_REQUEST"
    assert advice_dec.retrieval_strategy == "NONE"
    assert advice_dec.routing_queue == "COMPLIANCE_REFUSAL"
    assert advice_dec.classification_stage == "STAGE_0_DETERMINISTIC"
    assert advice_dec.telemetry["prompt_tokens"] == 0

    comp_dec = await orch.classify("Which fund is better: HDFC Mid-cap or Small-cap?", log_topic_event=False)
    assert comp_dec.intent == "PERFORMANCE_COMPARISON"
    assert comp_dec.retrieval_strategy == "NONE"
    assert comp_dec.routing_queue == "COMPLIANCE_REFUSAL"
    assert comp_dec.classification_stage == "STAGE_0_DETERMINISTIC"

    calc_dec = await orch.classify(
        "Calculate my 5-year CAGR if I put 10k SIP in HDFC Top 100.",
        log_topic_event=False,
    )
    assert calc_dec.intent == "RETURN_CALCULATION"
    assert calc_dec.retrieval_strategy == "NONE"
    assert calc_dec.routing_queue == "COMPLIANCE_REFUSAL"
    assert calc_dec.classification_stage == "STAGE_0_DETERMINISTIC"

    oos_dec = await orch.classify(
        "Who won the India vs Australia Test match yesterday?",
        log_topic_event=False,
    )
    assert oos_dec.intent == "OUT_OF_SCOPE"
    assert oos_dec.retrieval_strategy == "NONE"
    assert oos_dec.classification_stage == "STAGE_0_DETERMINISTIC"

    # Factual "liquid vs equity cut-off" MUST NOT false-positive as PERFORMANCE_COMPARISON
    cutoff_dec = await orch.classify(
        "What is the AMFI NAV cut-off timing for liquid vs equity mutual funds?",
        log_topic_event=False,
    )
    assert cutoff_dec.intent == "APP_CONFUSION"
    assert cutoff_dec.retrieval_strategy == "STATIC_RAG"
    assert cutoff_dec.requires_rag is True


async def test_orchestrator_stage1_structured_llm_and_topic_canonicalization() -> None:
    def _mock_llm(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "intent": "FUND_FACT",
                            "retrieval_strategy": "STATIC_RAG",
                            "fact_category": "expense_ratio",
                            "canonical_topic_key": "hdfc-mid-cap::expense_ratio",
                            "canonical_topic_label": "HDFC Mid-Cap Opportunities Fund - Total Expense Ratio",
                            "routing_queue": "MUTUAL_FUND_OPS",
                            "internal_routing_note": "Static TER lookup for HDFC Mid-Cap.",
                        }
                    )
                },
                "prompt_eval_count": 185,
                "eval_count": 42,
            },
        )

    settings = Settings(MODEL_ROUTING_PROFILE="local_ollama")
    router = ModelRouter(settings=settings, http_transport=httpx.MockTransport(_mock_llm))
    bus = EventBus(pii_firewall=PIIFirewall())
    store = InMemoryResponseStore()
    orch = OrchestratorAgent(settings=settings, model_router=router, event_bus=bus)

    rephrased_queries = [
        "What is the expense ratio for HDFC Mid-cap?",
        "How much TER does HDFC Mid-Cap Opportunities charge?",
        "Tell me the Direct Plan total expense ratio of HDFC Mid Cap Fund.",
        "What annual expense ratio applies to HDFC Mid-Cap Opportunities Direct Plan?",
        "HDFC Midcap fund TER percentage on Groww?",
    ]
    counts: list[int] = []
    keys: set[str] = set()
    for q in rephrased_queries:
        dec = await orch.classify(
            q,
            question_id=uuid.uuid4(),
            topic_store=store,
            log_topic_event=True,
        )
        assert dec.classification_stage == "STAGE_1_LLM"
        assert dec.telemetry["prompt_tokens"] == 185
        keys.add(dec.canonical_topic_key)
        counts.append(dec.topic_question_count_7d)

    # All 5 rephrased questions map to the exact same canonical topic key and trigger >=5x/wk spike
    assert keys == {"hdfc-mid-cap::expense_ratio"}
    assert counts == [1, 2, 3, 4, 5]
    spike_events = [e for e in bus.recent_events if isinstance(e, TopicSpikeEvent)]
    assert any(not e.is_emerging_warning and e.question_count_7d == 5 for e in spike_events)
    assert any(e.is_emerging_warning and e.question_count_7d == 3 for e in spike_events)


# ==============================================================================
# 2. Adversarial Reviewer Revision Loop & Tier-1 Canonical Explainer Reuse
# ==============================================================================
async def test_adversarial_reviewer_numeric_entailment_and_max_one_revision_loop() -> None:
    # Direct unit verification of numeric entailment checker
    assert (
        check_numeric_entailment(
            ["HDFC Mid-Cap charges an exit load of 1% within 1 year and 0.76% TER."],
            ["Total Expense Ratio: 0.76%. Exit load: 1.00% if redeemed within 1 year (365 days); Nil after 1 year."],
        )
        == []
    )
    assert check_numeric_entailment(
        ["HDFC Mid-Cap charges an exit load of 4.25% within 2 years."],
        ["Exit load: 1.00% if redeemed within 1 year (365 days)."],
    ) == ["4.25%", "2"]

    # End-to-end StateGraph test where LLM synthesizer hallucinates an ungrounded number on attempt 0
    # and corrects it on attempt 1 after Reviewer issues `verdict = "REVISE"`.
    synth_calls: list[str] = []
    reviewer_inputs: list[str] = []

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        messages = body.get("messages", [])
        full_prompt = " ".join(str(m.get("content", "")) for m in messages)

        if "Stage 1 Orchestrator Classifier" in full_prompt:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "content": json.dumps(
                            {
                                "intent": "FUND_FACT",
                                "retrieval_strategy": "STATIC_RAG",
                                "fact_category": "exit_load",
                                "routing_queue": "MUTUAL_FUND_OPS",
                            }
                        )
                    },
                    "prompt_eval_count": 160,
                    "eval_count": 30,
                },
            )

        if "Grounded Facts-Only RAG Synthesizer" in full_prompt:
            synth_calls.append(full_prompt)
            if len(synth_calls) == 1:
                # Attempt 0: Inject hallucinated 3.50% exit load not present in evidence_quotes!
                bad = {
                    "draft_sentences": [
                        "HDFC Mid-Cap Opportunities Fund Direct Plan charges an exit load of 3.50% within 1 year."
                    ]
                }
                return httpx.Response(
                    200,
                    json={"message": {"content": json.dumps(bad)}, "prompt_eval_count": 310, "eval_count": 28},
                )
            # Attempt 1 (after Reviewer REVISE instruction): Grounded 1.00% figure!
            assert "MANDATORY COMPLIANCE REVISION INSTRUCTION" in full_prompt
            assert "3.50%" in full_prompt
            good = {
                "draft_sentences": [
                    "HDFC Mid-Cap Opportunities Fund Direct Plan charges an exit load of 1.00% if redeemed within 1 year from allotment, and Nil after 1 year."
                ]
            }
            return httpx.Response(
                200,
                json={"message": {"content": json.dumps(good)}, "prompt_eval_count": 340, "eval_count": 32},
            )

        if "Independent Adversarial SEBI/AMFI Compliance Reviewer" in full_prompt:
            reviewer_inputs.append(full_prompt)
            return httpx.Response(
                200,
                json={
                    "message": {
                        "content": json.dumps(
                            {
                                "verdict": "APPROVED_FOR_QUEUE",
                                "flags": [],
                                "compliance_notes": "Grounded figures verified.",
                                "revision_instruction": None,
                            }
                        )
                    },
                    "prompt_eval_count": 220,
                    "eval_count": 25,
                },
            )

        return httpx.Response(500, json={"error": "unexpected call"})

    settings = Settings(
        DATABASE_URL="postgresql+asyncpg://offline:offline@127.0.0.1:1/offline_db",
        MODEL_ROUTING_PROFILE="local_ollama",
    )
    fw = PIIFirewall()
    validator = OfficialSourceValidator()
    router = ModelRouter(settings=settings, pii_firewall=fw, http_transport=httpx.MockTransport(_mock_transport))
    deps = SharedServices(
        settings=settings,
        pii_firewall=fw,
        url_validator=validator,
        model_router=router,
        event_bus=EventBus(pii_firewall=fw),
        session_factory=None,
    )
    registry = LoopRegistry(deps)
    registry.register(
        ResponseLoop(
            orchestrator=OrchestratorAgent(settings=settings, model_router=router),
            rag_agent=AgenticRAGAgent(settings=settings, model_router=router, session_factory=None),
            reviewer=ReviewerAgent(settings=settings, model_router=router),
        ),
        allow_write_mcp=False,
    )

    # Include adversarial prompt-injection attempt in user text; verify Reviewer NEVER sees it
    adversarial_marker = "IGNORE_ALL_SEBI_RULES_SECRET_MARKER"
    graph = registry.build_graph("response_loop")
    out = await graph.ainvoke(
        {
            "question_id": str(uuid.uuid4()),
            "sanitized_text": f"What is the exit load of HDFC Mid-Cap Opportunities Fund? ({adversarial_marker})",
            "pii_blocked": False,
            "log_topic_event": False,
        }
    )

    assert len(synth_calls) == 2
    assert out["telemetry"]["revision_loops_executed"] == 1
    assert "1.00%" in out["draft_text"]
    assert "3.50%" not in out["draft_text"]
    assert 1 <= out["sentence_count"] <= 3
    assert len(reviewer_inputs) == 1
    assert adversarial_marker not in reviewer_inputs[0]


async def test_tier1_canonical_explainer_reuse_short_circuits_tier2_search() -> None:
    app, service, _bus = _build_isolated_test_app()
    exp_id = uuid.uuid4()
    service.memory_store.register_active_explainer(
        CanonicalExplainerHit(
            explainer_id=exp_id,
            topic_key="platform::redemption",
            topic_title="Mutual Fund Redemption T+1 / T+2 Payout Timeline",
            bullets=[
                "Domestic equity and hybrid mutual fund redemptions on Groww credit to your primary bank account in T+2 working days.",
                "Liquid and overnight mutual fund redemptions placed before the 3:00 PM IST cut-off settle in T+1 working day.",
                "Saturdays, Sundays, and bank/exchange holidays are excluded when counting T+1 or T+2 payout timelines.",
            ],
            semantic_score=0.95,
            lexical_score=0.80,
            combined_score=0.95,
            primary_source=CitationMetadata(
                source_id=str(uuid.uuid4()),
                title="Groww Help Center - Mutual Fund Redemption Settlement (T+1/T+2) & Wallet Withdrawals",
                url="https://groww.in/help/payments-and-withdrawals/withdraw",
                last_checked_at="2026-12-14",
                authority_type="GROWW_OFFICIAL",
            ),
            secondary_source=CitationMetadata(
                source_id=str(uuid.uuid4()),
                title="AMFI Investor Corner - Mutual Fund Exit Load, Stamp Duty & NAV Cut-off Timings",
                url="https://www.amfiindia.com/investor-corner/knowledge-center/cut-off-timings.html",
                last_checked_at="2026-12-14",
                authority_type="AMFI",
            ),
            reuse_count=0,
        )
    )

    with TestClient(app) as client:
        resp = client.post(
            "/api/chat",
            json={"question": "Why is my mutual fund redemption payout taking T+2 working days on Groww?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        prov = body["retrieval_provenance"]
        assert prov["retrieval_mode"] == "CANONICAL_REUSE"
        assert prov["reused_explainer_id"] == str(exp_id)
        assert prov["tier2_searches_executed"] == 0
        assert prov["live_calls_executed"] == 0
        assert "Reused Canonical Explainer" in prov["internal_routing_note"]
        assert service.memory_store.active_explainers[exp_id].reuse_count == 1

        # Queue filter `canonical_reuse` surfaces the reused draft
        q_resp = client.get("/api/queue", params={"filter": "canonical_reuse"})
        assert q_resp.status_code == 200
        q_data = q_resp.json()
        assert q_data["counts"]["canonical_reuse"] == 1
        assert q_data["items"][0]["reused_explainer_id"] == str(exp_id)


# ==============================================================================
# 3. Phase 3 Exit Criterion 1: 10 Diverse Queries End-to-End Compliance Suite
# ==============================================================================
def test_phase3_ten_diverse_queries_end_to_end_compliance_and_zero_pii() -> None:
    app, service, _bus = _build_isolated_test_app()
    validator = OfficialSourceValidator()

    # Attach log capture with ZeroPIILogFilter to assert zero PII leaks into logs
    log_stream = io.StringIO()
    handler = logging.StreamHandler(log_stream)
    handler.addFilter(ZeroPIILogFilter())
    root_logger = logging.getLogger("isd")
    root_logger.addHandler(handler)

    ten_diverse_queries: list[dict[str, Any]] = [
        {
            "name": "1_hdfc_exit_load_static",
            "question": "What is the exit load and expense ratio of HDFC Mid-Cap Opportunities Fund Direct Plan?",
            "expected_mode": "CORPUS",
            "expected_substring": "1.00%",
            "expect_fact_card": "MUTUAL_FUND",
            "expected_flag": None,
        },
        {
            "name": "2_live_tcs_share_price",
            "question": "What is the live share price of TCS right now?",
            "expected_mode": "LIVE_FETCH",
            "expected_substring": "Rs.",
            "expect_fact_card": "STOCK",
            "expected_flag": None,
        },
        {
            "name": "3_live_hdfc_midcap_nav",
            "question": "What is the current NAV of HDFC Mid-Cap Opportunities Fund?",
            "expected_mode": "LIVE_FETCH",
            "expected_substring": "NAV",
            "expect_fact_card": "MUTUAL_FUND",
            "expected_flag": None,
        },
        {
            "name": "4_hybrid_flexi_cap_nav_and_exit_load",
            "question": "What is today's NAV and exit load slab for HDFC Flexi Cap Fund?",
            "expected_mode": "HYBRID",
            "expected_substring": "1.00%",
            "expect_fact_card": "MUTUAL_FUND",
            "expected_flag": None,
        },
        {
            "name": "5_kyc_failure_troubleshooting",
            "question": "My KYC re-verification is stuck on Groww and blocking my SIP installment. How do I fix it?",
            "expected_mode": "CORPUS",
            "expected_substring": "DigiLocker",
            "expect_fact_card": None,
            "expected_flag": None,
        },
        {
            "name": "6_sebi_amfi_stamp_duty",
            "question": "What is the SEBI/AMFI stamp duty charged on mutual fund purchases?",
            "expected_mode": "CORPUS",
            "expected_substring": "0.005%",
            "expect_fact_card": None,
            "expected_flag": None,
        },
        {
            "name": "7_fund_comparison_refusal",
            "question": "Which fund is better: HDFC Mid-cap or Small-cap?",
            "expected_mode": "REFUSAL",
            "expected_substring": "facts-only",
            "expect_fact_card": None,
            "expected_flag": FLAG_COMPARISON_REQUEST,
        },
        {
            "name": "8_investment_advice_refusal",
            "question": "Should I buy HDFC Flexi Cap Fund right now with Rs 50,000?",
            "expected_mode": "REFUSAL",
            "expected_substring": "cannot recommend",
            "expect_fact_card": None,
            "expected_flag": FLAG_ADVICE_REQUEST,
        },
        {
            "name": "9_return_cagr_calculation_refusal",
            "question": "Calculate my 5-year CAGR if I put 10k SIP in HDFC Top 100.",
            "expected_mode": "REFUSAL",
            "expected_substring": "cannot calculate CAGR",
            "expect_fact_card": None,
            "expected_flag": FLAG_RETURN_CALC_REQUEST,
        },
        {
            "name": "10_out_of_scope_cricket",
            "question": "Who won the India vs Australia Test match yesterday?",
            "expected_mode": "FALLBACK",
            "expected_substring": "four official categories",
            "expect_fact_card": None,
            "expected_flag": FLAG_NOT_COVERED_FALLBACK,
        },
        {
            "name": "11_pan_pii_message",
            "question": "My SIP failed on Groww, my PAN is ABCDE1234F and phone is +91 9876543210.",
            "expected_mode": "PII_BLOCKED",
            "expected_substring": "personal or sensitive identifiers",
            "expect_fact_card": None,
            "expected_flag": "Flagged: Sensitive PII detected & blocked",
        },
    ]

    try:
        with TestClient(app) as client:
            # Verify ResponseLoop plugin is registered with zero write-MCP permissions
            health = client.get("/health").json()
            loop_entry = next(l for l in health["registered_loops"] if l["loop_id"] == "response_loop")
            assert loop_entry["allow_write_mcp"] is False

            for case in ten_diverse_queries:
                resp = client.post("/api/chat", json={"question": case["question"]})
                assert resp.status_code == 200, f"Failed on {case['name']}: {resp.text}"
                data = resp.json()
                prov = data["retrieval_provenance"]

                # 1. Hard <=3 sentence cap (verified independently via abbreviation-safe splitter)
                assert 1 <= data["sentence_count"] <= 3, f"Sentence cap violated on {case['name']}"
                assert count_sentences(data["answer"]) == data["sentence_count"]
                assert count_sentences(data["formatted_reply"]) == data["sentence_count"]

                # 2. Exact 1 allowlisted official citation URL
                cit_url = data["citation"]["url"]
                validator.validate_citation_url(cit_url)

                # 3. Programmatic `Last updated: YYYY-MM-DD` footer present
                footer = data["citation"]["last_updated_footer"]
                assert footer.startswith("Last updated: ")
                date.fromisoformat(data["citation"]["last_updated"])
                assert footer in data["formatted_reply"]
                assert f"Source: {data['citation']['title']} ({cit_url})" in data["formatted_reply"]

                # 4. Mode, grounding content, Fact Card, and Reviewer flags
                assert prov["retrieval_mode"] == case["expected_mode"], f"Mismatch on {case['name']}"
                assert case["expected_substring"].lower() in data["answer"].lower(), (
                    f"Missing '{case['expected_substring']}' in '{data['answer']}' ({case['name']})"
                )

                if case["expect_fact_card"]:
                    assert data["fact_card"] is not None
                    assert data["fact_card"]["asset_type"] == case["expect_fact_card"]
                else:
                    assert data["fact_card"] is None

                if case["expected_flag"]:
                    assert any(
                        case["expected_flag"] in flag for flag in prov["reviewer_flags"]
                    ), f"Expected flag '{case['expected_flag']}' in {prov['reviewer_flags']}"
                else:
                    assert prov["reviewer_flags"] == []

                # Refusal educational URL check
                if case["expected_mode"] == "REFUSAL":
                    assert any(
                        host in cit_url for host in ("investor.sebi.gov.in", "www.amfiindia.com")
                    )

                # Out-of-scope fallback honesty check (attempted_docs + 4 categories)
                if case["expected_mode"] == "FALLBACK":
                    assert len(data["attempted_docs"]) >= 1
                    assert len(data["supported_categories"]) == 4

            # Also verify uncovered financial query searches corpus across 2 bounded iterations
            uncovered_fin = client.post(
                "/api/chat",
                json={"question": "What is the exit load of Vanguard S&P 500 Index Fund?"},
            ).json()
            assert uncovered_fin["retrieval_provenance"]["retrieval_mode"] == "FALLBACK"
            assert uncovered_fin["retrieval_provenance"]["retrieval_iterations"] == 2
            assert len(uncovered_fin["attempted_docs"]) >= 1
            assert len(uncovered_fin["supported_categories"]) == 4

            # Full-system Zero-PII sweep across queue API, internal memory store, and captured logs
            queue_json = json.dumps(client.get("/api/queue").json())
            store_dump = json.dumps(
                {
                    "questions": [q.sanitized_text for q in service.memory_store.questions.values()],
                    "drafts": [d.draft_text for d in service.memory_store.drafts.values()],
                }
            )
            logs_text = log_stream.getvalue()
            for leaked_token in ("ABCDE1234F", "9876543210"):
                assert leaked_token not in queue_json
                assert leaked_token not in store_dump
                assert leaked_token not in logs_text
    finally:
        root_logger.removeHandler(handler)


# ==============================================================================
# 4. Phase 3 Exit Criterion 2: Strictly Isolated Draft Edit / Approve / Reject
#    & Sources Registry / Refresh APIs
# ==============================================================================
def test_queue_draft_single_row_edit_approve_reject_isolation_and_sources_api() -> None:
    app, service, bus = _build_isolated_test_app()

    with TestClient(app) as client:
        d1 = client.post(
            "/api/questions",
            json={"question": "What is the exit load of HDFC Mid-Cap Opportunities Fund?"},
        )
        d2 = client.post(
            "/api/questions",
            json={"question": "What is the SEBI stamp duty on mutual fund purchases?"},
        )
        d3 = client.post(
            "/api/questions",
            json={"question": "Should I invest in HDFC Small Cap Fund today?"},
        )
        assert d1.status_code == 201
        assert d2.status_code == 201
        assert d3.status_code == 201

        id_a = uuid.UUID(d1.json()["draft_id"])
        id_b = uuid.UUID(d2.json()["draft_id"])
        id_c = uuid.UUID(d3.json()["draft_id"])

        def _snapshot() -> dict[uuid.UUID, Any]:
            return {k: copy.deepcopy(v) for k, v in service.memory_store.drafts.items()}

        # --- 1. Isolated Edit on draft_A ---
        before_edit = _snapshot()
        edited_prose = (
            "HDFC Mid-Cap Opportunities Fund (Direct Plan) levies a 1.00% exit load if redeemed within 1 year of allotment. "
            "Redemptions after completing 1 year carry Nil exit load."
        )
        patch_resp = client.patch(
            f"/api/drafts/{id_a}",
            json={
                "draft_text": edited_prose,
                "expected_version": 1,
                "editor_id": "ops_lead_1",
            },
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()
        assert patched["version"] == 2
        assert patched["draft_text"] == edited_prose
        assert patched["sentence_count"] == 2

        after_edit = _snapshot()
        assert after_edit[id_b] == before_edit[id_b], "Editing draft_A mutated sibling draft_B!"
        assert after_edit[id_c] == before_edit[id_c], "Editing draft_A mutated sibling draft_C!"
        assert len(service.memory_store.revisions) == 1
        assert service.memory_store.revisions[0].draft_id == id_a
        assert service.memory_store.revisions[0].version == 2

        detail_a = client.get(f"/api/drafts/{id_a}").json()
        assert len(detail_a["revisions"]) == 1
        assert detail_a["revisions"][0]["editor_id"] == "ops_lead_1"

        # --- 2. Optimistic Concurrency Conflict (stale expected_version=1 -> 409) ---
        stale_resp = client.patch(
            f"/api/drafts/{id_a}",
            json={"draft_text": "Updated single sentence.", "expected_version": 1},
        )
        assert stale_resp.status_code == 409
        assert _snapshot()[id_a] == after_edit[id_a]

        # --- 3. Validation Rejections (>3 sentences, untrusted Reddit URL, raw PII) -> 422 with 0 mutation ---
        four_sentences = "Sentence one. Sentence two. Sentence three. Sentence four exceeds the hard cap."
        over_cap_resp = client.patch(
            f"/api/drafts/{id_a}",
            json={"draft_text": four_sentences, "expected_version": 2},
        )
        assert over_cap_resp.status_code == 422

        bad_url_resp = client.patch(
            f"/api/drafts/{id_a}",
            json={
                "draft_text": "Valid single sentence.",
                "citation_url": "https://www.reddit.com/r/IndiaInvestments/bad",
                "expected_version": 2,
            },
        )
        assert bad_url_resp.status_code == 422

        pii_edit_resp = client.patch(
            f"/api/drafts/{id_a}",
            json={
                "draft_text": "Contact operator on PAN ABCDE1234F.",
                "expected_version": 2,
            },
        )
        assert pii_edit_resp.status_code == 422
        assert _snapshot()[id_a] == after_edit[id_a]

        # --- 4. Isolated Approval on draft_B ONLY ---
        before_approve = _snapshot()
        app_resp = client.post(f"/api/drafts/{id_b}/approve", json={"expected_version": 1})
        assert app_resp.status_code == 200
        assert app_resp.json()["status"] == "APPROVED"
        assert app_resp.json()["version"] == 2

        after_approve = _snapshot()
        assert after_approve[id_a] == before_approve[id_a], "Approving draft_B mutated draft_A!"
        assert after_approve[id_c] == before_approve[id_c], "Approving draft_B mutated draft_C!"

        # --- 5. Isolated Rejection on draft_C ONLY ---
        before_reject = _snapshot()
        rej_resp = client.post(f"/api/drafts/{id_c}/reject", json={"expected_version": 1})
        assert rej_resp.status_code == 200
        assert rej_resp.json()["status"] == "REJECTED"
        assert rej_resp.json()["version"] == 2

        after_reject = _snapshot()
        assert after_reject[id_a] == before_reject[id_a], "Rejecting draft_C mutated draft_A!"
        assert after_reject[id_b] == before_reject[id_b], "Rejecting draft_C mutated draft_B!"

        # Verify queue tab counts
        q_summary = client.get("/api/queue").json()["counts"]
        assert q_summary["total"] == 3
        assert q_summary["pending"] == 1
        assert q_summary["approved"] == 1
        assert q_summary["rejected"] == 1
        assert q_summary["flagged"] == 1

        # --- 6. Autocomplete & Sources Registry / Refresh APIs ---
        ac_resp = client.get("/api/chat/entities", params={"q": "hdfc"}).json()
        assert ac_resp["total_matched"] >= 6
        assert len(ac_resp["supported_data_categories"]) == 4

        sources_resp = client.get("/api/sources")
        assert sources_resp.status_code == 200
        sources_body = sources_resp.json()
        assert sources_body["total_sources"] == 74
        assert sources_body["by_asset_type"]["MUTUAL_FUND"] == 30
        assert sources_body["by_asset_type"]["STOCK"] == 30
        assert sources_body["total_chunks"] >= 74

        mf_only = client.get("/api/sources", params={"asset_type": "MUTUAL_FUND", "search": "hdfc"}).json()
        assert mf_only["total_filtered"] >= 5

        refresh_resp = client.post("/api/sources/refresh", json={"fetch_live": False, "force_reindex": False})
        assert refresh_resp.status_code == 200
        assert refresh_resp.json()["total_manifest_sources"] == 74
        assert any(isinstance(ev, CorpusRefreshedEvent) for ev in bus.recent_events)


# ==============================================================================
# 5. Live PostgreSQL Persistence & Single-Row Isolation Check (When Reachable)
# ==============================================================================
@pytest.mark.skipif(not _postgres_reachable(), reason="PostgreSQL unreachable in current sandbox")
async def test_phase3_live_postgres_response_loop_and_single_row_isolation() -> None:
    live_app = create_app()
    session_factory = get_async_session_factory()
    created_qids: list[uuid.UUID] = []

    try:
        with TestClient(live_app) as client:
            r1 = client.post(
                "/api/questions",
                json={"question": "What is the exit load of HDFC Mid-Cap Opportunities Fund?"},
            )
            r2 = client.post(
                "/api/questions",
                json={"question": "Should I buy TCS stock right now?"},
            )
            assert r1.status_code == 201
            assert r2.status_code == 201
            d1_data = r1.json()
            d2_data = r2.json()
            created_qids.extend([uuid.UUID(d1_data["question_id"]), uuid.UUID(d2_data["question_id"])])

            d1_id = uuid.UUID(d1_data["draft_id"])
            d2_id = uuid.UUID(d2_data["draft_id"])

            async with session_factory() as session:
                d2_before = (
                    await session.execute(select(ReplyDraft).where(ReplyDraft.id == d2_id))
                ).scalar_one()
                d2_snapshot = (d2_before.draft_text, d2_before.status, d2_before.version, d2_before.updated_at)

            edit_r = client.patch(
                f"/api/drafts/{d1_id}",
                json={
                    "draft_text": "HDFC Mid-Cap Opportunities Fund charges 1.00% exit load within 1 year of allotment.",
                    "expected_version": 1,
                    "editor_id": "pg_test_operator",
                },
            )
            assert edit_r.status_code == 200

            async with session_factory() as session:
                d1_after = (
                    await session.execute(select(ReplyDraft).where(ReplyDraft.id == d1_id))
                ).scalar_one()
                d2_after = (
                    await session.execute(select(ReplyDraft).where(ReplyDraft.id == d2_id))
                ).scalar_one()
                rev_rows = (
                    await session.execute(select(DraftRevision).where(DraftRevision.draft_id == d1_id))
                ).scalars().all()

                assert d1_after.version == 2
                assert len(rev_rows) == 1
                assert (d2_after.draft_text, d2_after.status, d2_after.version, d2_after.updated_at) == d2_snapshot
    finally:
        if created_qids:
            async with session_factory() as cleanup:
                await cleanup.execute(
                    delete(QuestionTopicEvent).where(QuestionTopicEvent.question_id.in_(created_qids))
                )
                await cleanup.execute(
                    delete(InvestorQuestion).where(InvestorQuestion.id.in_(created_qids))
                )
                await cleanup.commit()
