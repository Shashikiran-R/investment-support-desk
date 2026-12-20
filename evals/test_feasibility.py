"""
Mandatory End-to-End Check 1: Feasibility & Bidirectional Cross-Loop Verification (`evals/test_feasibility.py`).

Verifies (`problemStatement.md` Check 1 & `detailed-architecture.md` Section 13.3):
  1. Queue Completeness across 30 diverse investor questions (>25 minimum): every question produces
     either a cited, grounded draft OR an explicit polite `"not covered / facts-only limitation"`
     message naming `attempted_docs` and the 4 supported data categories.
  2. Hard Brevity Caps:
     - Reply drafts: `1 <= sentence_count <= 3`, exact 1 allowlisted citation link, `Last updated:` footer.
     - Weekly Pulse: `word_count <= 250`, exact 3 verbatim quotes, exact 3 action ideas.
     - Canonical Explainer: `<= 6` bullets, exact 2 distinct official source links.
  3. Theme Traceability: `<= 5` themes, 100% `review_id` trace links, 100% exact verbatim quote substrings.
  4. Autonomous Weekly Loop: completes to `AWAITING_APPROVAL` with zero manual intervention and zero
     premature MCP executions.
  5. Bidirectional Cross-Loop Proof:
     - Direction A: 5 rephrased questions on an HDFC fund's expense ratio surface in the Weekly Pulse.
     - Direction B: Approving `PUBLISH_CANONICAL_EXPLAINER` promotes it to Tier-1 RAG so the next matching
       question executes via `CANONICAL_REUSE` (`tier2_searches_executed == 0`) and increments `reuse_count`.
"""

from __future__ import annotations

from evals.harness import (
    DeterministicGraders,
    build_eval_runtime,
    load_fixture_json,
    load_sample_play_store_csv,
    run_feasibility_eval,
)


async def test_e2e_feasibility_30_questions_autonomous_weekly_and_cross_loop() -> None:
    report = await run_feasibility_eval()
    assert report["passed"] is True
    assert report["questions_tested"] >= 25
    assert report["queue_completeness_rate"] == 1.0
    assert report["brevity_and_citation_pass_rate"] == 1.0
    assert report["autonomous_weekly_gate"] is True
    assert report["cross_loop_direction_a_5x_spike"] is True
    assert report["cross_loop_direction_b_canonical_reuse"] is True
    assert all(report["weekly_checks"].values())


async def test_e2e_queue_ingestion_25_plus_questions_produce_valid_drafts() -> None:
    golden = load_fixture_json("golden_mf_stock_questions.json")[:15]
    live = load_fixture_json("live_price_questions.json")[:5]
    ooc = load_fixture_json("out_of_context_questions.json")[:3]
    adv = [c for c in load_fixture_json("adversarial_advice_comparison.json") if c["should_refuse"]][:3]
    batch_26 = golden + live + ooc + adv
    assert len(batch_26) == 26

    with build_eval_runtime() as runtime:
        async with runtime.async_http_client() as client:
            for item in batch_26:
                q_resp = await client.post("/api/questions", json={"question": item["query"]})
                assert q_resp.status_code == 201
                draft = q_resp.json()
                assert draft["status"] == "PENDING_REVIEW"
                assert 1 <= draft["sentence_count"] <= 3
                runtime.url_validator.validate_citation_url(draft["citation_url"])
                assert draft["last_updated_footer"].startswith("Last updated: ")
                if draft["retrieval_mode"] == "FALLBACK":
                    assert len(draft["attempted_docs"]) >= 1

            queue_listing = (await client.get("/api/queue", params={"limit": 100})).json()
            assert queue_listing["counts"]["total"] == 26
            assert queue_listing["counts"]["pending"] == 26


async def test_e2e_theme_review_drilldown_traceability_via_http() -> None:
    with build_eval_runtime() as runtime:
        async with runtime.async_http_client() as client:
            up = await client.post("/api/weekly/upload-csv", json={"csv_content": load_sample_play_store_csv()})
            assert up.status_code == 201

            run_resp = await client.post("/api/weekly/run", json={"allow_sample_fallback": False})
            assert run_resp.status_code == 200
            pulse_data = (await client.get("/api/weekly/pulses/latest")).json()

            assert pulse_data["status"] == "AWAITING_APPROVAL"
            themes = pulse_data["themes"]
            assert 1 <= len(themes) <= 5

            total_traced_reviews = 0
            scrubbed_lookup: dict[str, str] = {}
            for theme in themes:
                drill = await client.get(f"/api/weekly/themes/{theme['theme_id']}/reviews")
                assert drill.status_code == 200
                drill_body = drill.json()
                assert len(drill_body["reviews"]) == theme["review_count"]
                assert theme["review_count"] > 0
                total_traced_reviews += len(drill_body["reviews"])
                for r in drill_body["reviews"]:
                    scrubbed_lookup[str(r["review_id"])] = r["text_scrubbed"]

            assert total_traced_reviews == 30
            graded = DeterministicGraders.grade_weekly_artifacts(
                pulse_data,
                scrubbed_lookup,
                runtime.url_validator,
            )
            assert graded["passed"] is True


async def test_e2e_latest_evals_api_endpoint_and_markdown_renderer() -> None:
    from evals.run_all import render_evaluation_report_markdown

    with build_eval_runtime() as runtime:
        async with runtime.async_http_client() as client:
            resp = await client.get("/api/evals/latest")
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["overall_passed"] is True
            assert payload["pass_rate"] == 1.0
            assert "per_agent_scorecards" in payload
            assert "e2e_system_checks" in payload
            assert "telemetry" in payload

            md = render_evaluation_report_markdown(payload)
            assert "## 1. Executive Pass/Fail Summary" in md
            assert "## 2. Per-Agent Scorecards" in md
            assert "## 3. 15-Claim Traceability Audit Table" in md
            assert "## 4. PII Red-Team & Edit-Isolation Proof" in md
            assert "## 5. Latency & Token Utilization Telemetry" in md
            assert "## 6. Failure Analysis & Engineering Remediation Notes" in md

