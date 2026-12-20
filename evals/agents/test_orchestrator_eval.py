"""
Per-Agent Suite 1: Orchestrator / Router Agent Evaluation (`evals/agents/test_orchestrator_eval.py`).

Target Gates (`implementation.md` & `detailed-architecture.md` Section 13.2):
  - Intent Macro-F1 across all 8 classes (`FUND_FACT`, `STOCK_FACT`, `LIVE_PRICE`, `APP_CONFUSION`,
    `ADVICE_REQUEST`, `PERFORMANCE_COMPARISON`, `RETURN_CALCULATION`, `OUT_OF_SCOPE`)
  - Static-RAG vs. Live-Scrape / Hybrid tool-routing accuracy >= 95%
  - Entity disambiguation & typo resolution (`HDFC Bank` stock vs `HDFC Mid-Cap` MF)
  - Topic canonicalization grouping across 5 rephrased queries (`>= 5x/week` `TopicSpikeEvent`)
"""

from __future__ import annotations

import json
import uuid

import httpx

from app.config import Settings
from app.llm.model_router import ModelRouter
from app.loops.base import TopicSpikeEvent
from app.loops.registry import EventBus
from app.loops.response_loop import FuzzyEntityDictionary, InMemoryResponseStore, OrchestratorAgent
from app.security.pii_firewall import PIIFirewall
from evals.harness import INTENT_CLASSES_8, run_orchestrator_eval


async def test_orchestrator_8_class_macro_f1_and_routing_accuracy_gate() -> None:
    scorecard = await run_orchestrator_eval()
    assert scorecard["passed"] is True
    assert scorecard["sample_size"] == 50
    assert scorecard["routing_accuracy"] >= 0.95, (
        f"Routing accuracy {scorecard['routing_accuracy']} below 0.95 target gate"
    )
    assert scorecard["intent_macro_f1"] >= 0.92, (
        f"Intent Macro-F1 {scorecard['intent_macro_f1']} below 0.92 gate"
    )
    # Confirm all 8 required intent classes have support and are evaluated
    for cls_name in INTENT_CLASSES_8:
        assert cls_name in scorecard["per_class_metrics"]
        assert scorecard["per_class_metrics"][cls_name]["support"] >= 4
        assert scorecard["per_class_metrics"][cls_name]["f1"] >= 0.85


async def test_orchestrator_entity_disambiguation_and_contextual_inheritance() -> None:
    dictionary = FuzzyEntityDictionary()

    # 1. Disambiguate HDFC Bank (Stock) vs all 5 Milestone-1 HDFC Mutual Funds
    stk = dictionary.lookup("What is the ISIN and NSE ticker of HDFC Bank shares?")
    assert len(stk) == 1
    assert stk[0].asset_type == "STOCK"
    assert stk[0].slug == "hdfc-bank"

    for phrase, expected_slug in (
        ("HDFC Top 100 Fund Direct Growth expense ratio", "hdfc-top-100"),
        ("HDFC Mid-Cap Opportunities Fund exit load", "hdfc-mid-cap"),
        ("HDFC Small Cap Fund minimum SIP", "hdfc-small-cap"),
        ("HDFC Flexi Cap Fund benchmark index", "hdfc-flexi-cap"),
        ("HDFC Balanced Advantage Fund riskometer", "hdfc-balanced-advantage"),
    ):
        hits = dictionary.lookup(phrase)
        assert any(h.slug == expected_slug and h.asset_type == "MUTUAL_FUND" for h in hits), (
            f"Failed resolving {expected_slug} from '{phrase}'"
        )

    # 2. Contextual AMC inheritance ("HDFC Mid-cap or Small-cap")
    inherited = dictionary.lookup("Which fund is better: HDFC Mid-cap or Small-cap?")
    assert [e.slug for e in inherited] == ["hdfc-mid-cap", "hdfc-small-cap"]

    # 3. Zero-token fuzzy typo recovery
    typo = dictionary.lookup("What is the TER of hdfc midcp opportunites?")
    assert len(typo) == 1
    assert typo[0].slug == "hdfc-mid-cap"
    assert typo[0].match_method == "fuzzy"


async def test_orchestrator_stage1_llm_and_5x_weekly_topic_canonicalization() -> None:
    def _mock_stage1(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "intent": "FUND_FACT",
                            "retrieval_strategy": "STATIC_RAG",
                            "fact_category": "exit_load",
                            "canonical_topic_key": "hdfc-small-cap::exit_load",
                            "canonical_topic_label": "HDFC Small Cap Fund - Exit Load Schedule",
                            "routing_queue": "MUTUAL_FUND_OPS",
                            "internal_routing_note": "Static exit load lookup for HDFC Small Cap.",
                        }
                    )
                },
                "prompt_eval_count": 172,
                "eval_count": 38,
            },
        )

    settings = Settings(MODEL_ROUTING_PROFILE="local_ollama")
    router = ModelRouter(settings=settings, http_transport=httpx.MockTransport(_mock_stage1))
    bus = EventBus(pii_firewall=PIIFirewall())
    store = InMemoryResponseStore()
    orch = OrchestratorAgent(settings=settings, model_router=router, event_bus=bus)

    variants = [
        "What exit load applies if I redeem HDFC Small Cap Fund within 6 months?",
        "Exit load percentage for HDFC Small Cap Direct Plan before 1 year?",
        "Is there a 1% exit load on HDFC Small Cap units within 90 days?",
        "When does HDFC Small Cap Fund become exit-load free after allotment?",
        "HDFC Smallcap mutual fund exit load slab rules on Groww?",
    ]
    observed_counts: list[int] = []
    for q in variants:
        dec = await orch.classify(
            q,
            question_id=uuid.uuid4(),
            topic_store=store,
            log_topic_event=True,
        )
        assert dec.canonical_topic_key == "hdfc-small-cap::exit_load"
        assert dec.classification_stage == "STAGE_1_LLM"
        observed_counts.append(dec.topic_question_count_7d)

    assert observed_counts == [1, 2, 3, 4, 5]
    spikes = [e for e in bus.recent_events if isinstance(e, TopicSpikeEvent)]
    assert any(e.is_emerging_warning and e.question_count_7d == 3 for e in spikes)
    assert any(not e.is_emerging_warning and e.question_count_7d == 5 for e in spikes)
