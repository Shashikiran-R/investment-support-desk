"""
Per-Agent Suite 4: Weekly Loop Agents Evaluation (`evals/agents/test_weekly_loop_eval.py`).

Target Gates (`implementation.md` & `detailed-architecture.md` Section 13.2):
  - Constrained clustering strictly <= 5 themes (Top 3 flagged) & 100% `review_id` trace coverage
  - 100% verbatim quote exact-substring match against `play_store_reviews.text_scrubbed`
  - Weekly Pulse word count <= 250 words (including auto-tightening pass verification), exact 3 quotes, exact 3 actions
  - Canonical Explainer <= 6 facts-only bullets & exact 2 distinct allowlisted official links
  - Cross-Loop `>= 5x/week` FAQ spike inclusion in Weekly Pulse
  - Autonomous termination at `AWAITING_APPROVAL` with 4 staged actions & zero premature MCP writes
"""

from __future__ import annotations

from datetime import date

from app.loops.weekly_loop import (
    PulseGeneratorAgent,
    ReviewIngestionService,
    ThemeClusteringEngine,
    count_words,
)
from evals.harness import load_sample_play_store_csv, run_weekly_loop_eval


async def test_weekly_loop_full_scorecard_meets_all_hard_caps_and_traceability() -> None:
    scorecard = await run_weekly_loop_eval()
    assert scorecard["passed"] is True
    assert scorecard["ingested_reviews"] == 30
    assert scorecard["pii_redacted_reviews"] >= 5
    assert 1 <= scorecard["themes_count"] <= 5
    assert 1 <= scorecard["pulse_word_count"] <= 250
    assert scorecard["quotes_verbatim_verified"] == 3
    assert 1 <= scorecard["explainer_bullets_count"] <= 6
    assert scorecard["explainer_official_links_count"] == 2
    assert scorecard["faq_spike_5x_surfaced"] is True
    assert scorecard["zero_premature_mcp_dispatch"] is True
    assert scorecard["csv_pii_zero_leakage"] is True
    assert all(scorecard["checks"].values())


async def test_clustering_max_5_themes_and_pulse_word_cap_tightening() -> None:
    csv_text = load_sample_play_store_csv()
    ingestion = ReviewIngestionService(session_factory=None)
    scrubbed_reviews, summary = await ingestion.ingest_csv(csv_text)

    # All 30 rows covering 7 raw domain buckets MUST merge strictly to <= 5 themes
    assert summary.inserted_count == 30
    clustering = ThemeClusteringEngine()
    cluster_result = await clustering.cluster_reviews(scrubbed_reviews, max_themes=5)
    themes = cluster_result.themes
    assert len(themes) == 5
    assert sum(1 for t in themes if t.is_top_three) == 3

    # 100% review traceability: every scrubbed review links to a ranked theme
    linked_union = {r.id for t in themes for r in t.reviews}
    assert linked_union == {r.id for r in scrubbed_reviews}

    from app.loops.cross_loop import FAQSpikeSignal

    # Pulse generator stays strictly <= 250 words (and auto-tightens under tight budgets)
    pulse_gen = PulseGeneratorAgent()
    review_map = {r.id: r for r in scrubbed_reviews}
    spikes = [
        FAQSpikeSignal(
            canonical_topic_key="hdfc-mid-cap::expense_ratio",
            canonical_topic_label="HDFC Mid-Cap Opportunities Fund - Total Expense Ratio",
            question_count_7d=6,
        )
    ]
    pulse = await pulse_gen.generate_pulse(
        week_start=date(2026, 12, 13),
        week_end=date(2026, 12, 19),
        themes=themes,
        review_map=review_map,
        surfaced_faq_spikes=spikes,
    )
    assert pulse.word_count <= 250
    assert count_words(pulse.pulse_markdown) == pulse.word_count
    assert len(pulse.verbatim_quotes) == 3
    assert len(pulse.action_ideas) == 3
    review_text_by_id = {str(r.id): r.text_scrubbed for r in scrubbed_reviews}
    for q in pulse.verbatim_quotes:
        assert q.text in review_text_by_id[str(q.review_id)]

    # Verify auto-tightening pass under a strict 130-word ceiling
    tight_pulse = await pulse_gen.generate_pulse(
        week_start=date(2026, 12, 13),
        week_end=date(2026, 12, 19),
        themes=themes,
        review_map=review_map,
        surfaced_faq_spikes=spikes,
        max_words=130,
    )
    assert tight_pulse.word_count <= 130
