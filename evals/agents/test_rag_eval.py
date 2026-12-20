"""
Per-Agent Suite 2: Agentic RAG Agent Evaluation (`evals/agents/test_rag_eval.py`).

Target Gates (`implementation.md` & `detailed-architecture.md` Section 13.2):
  - Tier-1 Canonical Reuse hit rate == 100% (`tier2_searches_executed == 0`)
  - Tier-2 Hybrid Retrieval Recall@4 >= 92% across 30 golden MF/Stock/Regulatory/Platform queries
  - Live NAV / Live Stock Quote & Hybrid concurrent accuracy == 100%
  - Citation URL allowlist & corpus validity == 100%
  - Out-of-context fallback honesty == 100% (`attempted_docs` listed + 4 supported data categories,
    and bounded 2-iteration retry on uncovered financial product queries)
"""

from __future__ import annotations

import json

import httpx

from app.config import Settings
from app.llm.model_router import ModelRouter
from evals.harness import (
    DeterministicGraders,
    LLMJudgeGrader,
    ToolTrajectoryInspector,
    build_eval_runtime,
    load_fixture_json,
    run_rag_eval,
)


async def test_agentic_rag_full_scorecard_meets_all_target_gates() -> None:
    scorecard = await run_rag_eval()
    assert scorecard["passed"] is True
    assert scorecard["golden_static_count"] == 30
    assert scorecard["tier2_recall_at_4"] >= 0.92, (
        f"Tier-2 Recall@4 {scorecard['tier2_recall_at_4']} below 0.92 target gate"
    )
    assert scorecard["citation_validity_rate"] == 1.0
    assert scorecard["faithfulness_pass_rate"] >= 0.95
    assert scorecard["live_and_hybrid_accuracy"] == 1.0
    assert scorecard["tier1_canonical_reuse_hit_rate"] == 1.0
    assert scorecard["fallback_honesty_rate"] == 1.0


async def test_milestone_1_five_mandatory_hdfc_schemes_grounded_citations() -> None:
    golden_30 = load_fixture_json("golden_mf_stock_questions.json")
    m1_cases = [c for c in golden_30 if c.get("milestone_1_hdfc")]
    assert len(m1_cases) == 5

    with build_eval_runtime() as runtime:
        async with runtime.async_http_client() as client:
            for case in m1_cases:
                resp = await client.post("/api/chat", json={"question": case["query"]})
                assert resp.status_code == 200
                body = resp.json()
                contract = DeterministicGraders.grade_reply_contract(body, runtime.url_validator)
                assert contract["passed"] is True, f"Contract failed on {case['id']}: {contract}"
                assert "hdfcfund.com" in body["citation"]["url"]
                assert body["fact_card"] is not None
                assert body["fact_card"]["entity_slug"] == case["entity_slug"]
                for sub in case["expected_fact_substrings"]:
                    assert sub.lower() in body["answer"].lower()


async def test_bounded_self_correction_and_pinned_temp0_llm_judge() -> None:
    # Verify pinned temperature=0.0 LLM-as-a-Judge invokes ModelRouter with temperature=0.0
    captured_temperatures: list[float] = []

    def _mock_judge_transport(request: httpx.Request) -> httpx.Response:
        req_json = json.loads(request.content.decode("utf-8"))
        opts = req_json.get("options") or {}
        if "temperature" in opts:
            captured_temperatures.append(float(opts["temperature"]))
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "score": 1.0,
                            "passed": True,
                            "rationale": "Exact match against official HDFC AMC evidence quote.",
                        }
                    )
                },
                "prompt_eval_count": 140,
                "eval_count": 24,
            },
        )

    settings = Settings(MODEL_ROUTING_PROFILE="local_ollama")
    router = ModelRouter(settings=settings, http_transport=httpx.MockTransport(_mock_judge_transport))
    judge = LLMJudgeGrader(router, enable_live_llm=True)
    verdict = await judge.score_faithfulness(
        candidate_answer="HDFC Mid-Cap Opportunities Fund Direct Plan has a Total Expense Ratio of 0.76%.",
        evidence_quotes=["Total Expense Ratio (Direct Plan): 0.76%."],
    )
    assert verdict["passed"] is True
    assert verdict["temperature"] == 0.0
    assert captured_temperatures == [0.0]

    # Verify uncovered financial query performs bounded 2-iteration retry and names attempted_docs
    with build_eval_runtime() as runtime:
        async with runtime.async_http_client() as client:
            resp = await client.post(
                "/api/chat",
                json={"question": "What is the TER of Vanguard Total Stock Market Index Fund?"},
            )
            body = resp.json()
            traj = ToolTrajectoryInspector.inspect_response_trajectory(
                body,
                expected_mode="FALLBACK",
                min_iterations=2,
            )
            assert traj["passed"] is True
            assert traj["retrieval_iterations"] == 2
            assert len(body["attempted_docs"]) >= 1
            assert len(body["supported_categories"]) == 4
