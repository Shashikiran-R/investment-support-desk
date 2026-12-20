from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import logging
import re
import time
from typing import Any
import uuid

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings, get_settings
from app.llm.model_router import ModelRouter, ModelRouterError
from app.loops.cross_loop import FAQSpikeSignal
from app.loops.weekly_loop.clustering import ClusteredTheme
from app.loops.weekly_loop.ingestion import ScrubbedPlayStoreReview
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall

logger = logging.getLogger("isd.loops.weekly.pulse_generator")


class PulseValidationError(ValueError):
    """Raised when a Weekly Pulse violates word count, verbatim quote, or action count invariants."""


class VerbatimQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: str
    text: str
    theme_name: str
    rating: int = Field(ge=1, le=5)
    review_date: str


class ActionIdea(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    action: str
    owner: str = "Product & Growth"
    theme_name: str


class _LLMPulseDraftOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    executive_headline: str = ""
    verbatim_quotes: list[dict[str, Any]] = Field(default_factory=list)
    action_ideas: list[dict[str, Any]] = Field(default_factory=list)


class _LLMTightenOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    pulse_markdown: str


@dataclass(slots=True)
class WeeklyPulseResult:
    """Validated Weekly One-Page Pulse guaranteed to satisfy `word_count <= 250` and 3+3 trace invariants."""

    pulse_markdown: str
    word_count: int
    max_words: int
    top_themes: list[dict[str, Any]]
    verbatim_quotes: list[VerbatimQuote]
    action_ideas: list[ActionIdea]
    surfaced_faq_spikes: list[dict[str, Any]]
    emerging_faq_spikes: list[dict[str, Any]] = field(default_factory=list)
    tightening_applied: bool = False
    telemetry: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pulse_markdown": self.pulse_markdown,
            "word_count": self.word_count,
            "max_words": self.max_words,
            "top_themes": list(self.top_themes),
            "verbatim_quotes": [q.model_dump(mode="json") for q in self.verbatim_quotes],
            "action_ideas": [a.model_dump(mode="json") for a in self.action_ideas],
            "surfaced_faq_spikes": list(self.surfaced_faq_spikes),
            "emerging_faq_spikes": list(self.emerging_faq_spikes),
            "tightening_applied": self.tightening_applied,
            "telemetry": dict(self.telemetry),
        }


# Concrete domain-specific action blueprints indexed by canonical bucket
_ACTION_BLUEPRINTS: dict[str, tuple[str, str, str]] = {
    "Fees/Charges": (
        "Pre-Redemption Exit Load & Fee Breakdown",
        "Display FIFO exit-load free units, TER, and 0.005% stamp duty inline on order preview.",
        "MF Product & Checkout",
    ),
    "KYC": (
        "Live KRA / CKYC Status Tracker",
        "Surface real-time KRA validation stage and actionable document retry hints in KYC banner.",
        "Onboarding & Compliance Ops",
    ),
    "Payments": (
        "UPI Autopay & NAV Cut-Off Banner",
        "Show live mandate debit reconciliation state and 2:00/3:00 PM AMFI NAV cut-off countdown.",
        "Payments & SIP Growth",
    ),
    "Withdrawals": (
        "Redemption Settlement & UTR Timeline",
        "Add T+1/T+2 AMC payout stepper with NEFT/IMPS UTR reference on withdrawal cards.",
        "Payments & Settlement Ops",
    ),
    "Statements": (
        "One-Tap Tax & CAS Report Export",
        "Group STCG/LTCG columns clearly and cache ELSS 80C proof PDFs for instant download.",
        "Reporting & Tax Experience",
    ),
    "Orders/UI": (
        "Market-Open Order Book Resilience",
        "Pre-warm 9:15 AM quote WebSockets and debounce watchlist chart refreshes under peak load.",
        "Core Trading Engineering",
    ),
    "Onboarding": (
        "Streamlined E-Sign & Nominee Step",
        "Add resilient e-sign retry state preservation during first-time demat activation.",
        "Growth Activation Team",
    ),
}


def count_words(text: str) -> int:
    """Deterministic whitespace word counter matching DB `word_count <= 250` invariant."""
    return len(text.strip().split()) if text.strip() else 0


def extract_verbatim_substring(scrubbed_text: str, *, max_words: int = 18) -> str:
    """
    Extracts a clean verbatim slice `scrubbed_text[0:end]` without appending ellipses or altering
    any character, guaranteeing `slice in scrubbed_text` is strictly `True`.
    """
    raw = scrubbed_text.strip()
    if not raw:
        raise ValueError("Cannot extract verbatim quote from empty review text.")

    tokens = list(re.finditer(r"\S+", raw))
    if len(tokens) <= max_words:
        return raw

    end_pos = tokens[max_words - 1].end()
    # Trim trailing comma/semicolon while keeping exact slice membership
    candidate = raw[:end_pos].rstrip(",;:")
    return candidate if candidate and candidate in raw else raw[:end_pos]


def verify_verbatim_quotes(
    quotes: list[VerbatimQuote],
    review_map: dict[uuid.UUID, ScrubbedPlayStoreReview],
) -> None:
    """
    Code-level verifier asserting:
      1. Exact 3 quotes (`len(quotes) == 3`).
      2. Every `quote.review_id` maps to a real `ScrubbedPlayStoreReview` in `review_map`.
      3. `quote.text in review_map[uuid.UUID(quote.review_id)].text_scrubbed` holds verbatim.
    """
    if len(quotes) != 3:
        raise PulseValidationError(f"Weekly Pulse requires exact 3 verbatim quotes; got {len(quotes)}.")

    for idx, q in enumerate(quotes):
        try:
            rid = uuid.UUID(str(q.review_id))
        except ValueError as exc:
            raise PulseValidationError(f"Quote {idx + 1} has invalid UUID review_id '{q.review_id}'.") from exc

        if rid not in review_map:
            raise PulseValidationError(f"Quote {idx + 1} review_id '{rid}' not found in traced review_map.")

        quote_txt = q.text
        if not quote_txt or not quote_txt.strip():
            raise PulseValidationError(f"Quote {idx + 1} text cannot be empty.")

        source_scrubbed = review_map[rid].text_scrubbed
        if quote_txt not in source_scrubbed:
            raise PulseValidationError(
                f"Quote {idx + 1} failed verbatim substring verification against review '{rid}'."
            )


class PulseGeneratorAgent:
    """
    Weekly Loop Agent — Executive One-Page Weekly Pulse Generator (`pulse_generator.py`):
      - Synthesizes Top 3 Play Store themes + exact counts, 3 verified verbatim user quotes,
        3 concrete Product & Growth action ideas, and surfaced `>=5x/week` Response Loop FAQ spikes.
      - Enforces `word_count <= 250` via programmatic counter + automatic tightening pass.
      - Verifies `quote.text in review_map[quote.review_id].text_scrubbed` on all 3 quotes.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model_router: ModelRouter | None = None,
        pii_firewall: PIIFirewall | None = None,
        enable_llm_generation: bool = True,
    ) -> None:
        self._settings = settings or get_settings()
        self._model_router = model_router
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._enable_llm = enable_llm_generation

    async def generate_pulse(
        self,
        *,
        week_start: date,
        week_end: date,
        themes: list[ClusteredTheme],
        review_map: dict[uuid.UUID, ScrubbedPlayStoreReview],
        surfaced_faq_spikes: list[FAQSpikeSignal] | None = None,
        emerging_faq_spikes: list[FAQSpikeSignal] | None = None,
        max_words: int | None = None,
    ) -> WeeklyPulseResult:
        start = time.perf_counter()
        if not themes:
            raise PulseValidationError("Cannot generate Weekly Pulse without clustered themes.")
        if not review_map:
            raise PulseValidationError("Cannot generate Weekly Pulse with an empty review_map.")

        effective_max_words = min(250, max(60, int(max_words or self._settings.max_weekly_pulse_words)))
        spikes = list(surfaced_faq_spikes or [])
        emerging = list(emerging_faq_spikes or [])
        top_themes = [t for t in themes if t.is_top_three][:3] or themes[:3]
        total_reviews = sum(t.review_count for t in themes)

        # 1. Select deterministic baseline 3 verbatim quotes & 3 action ideas
        baseline_quotes = self._select_deterministic_quotes(
            top_themes=top_themes,
            all_themes=themes,
            review_map=review_map,
            quote_word_cap=16,
        )
        baseline_actions = self._select_deterministic_actions(
            top_themes=top_themes,
            spikes=spikes,
        )

        # 2. Optional structured LLM synthesis (with strict verbatim repair against review_map)
        headline = f"Groww Weekly Product & Support Pulse ({week_start.isoformat()} to {week_end.isoformat()})"
        quotes = baseline_quotes
        actions = baseline_actions
        prompt_tokens = 0
        completion_tokens = 0
        backend = "deterministic_pulse"

        if self._enable_llm and self._model_router is not None:
            llm_quotes, llm_actions, llm_tel = await self._try_llm_components(
                top_themes=top_themes,
                review_map=review_map,
                spikes=spikes,
                fallback_quotes=baseline_quotes,
                fallback_actions=baseline_actions,
            )
            quotes = llm_quotes
            actions = llm_actions
            prompt_tokens += int(llm_tel.get("prompt_tokens", 0))
            completion_tokens += int(llm_tel.get("completion_tokens", 0))
            if llm_tel.get("backend") == "model_router":
                backend = "model_router"

        # Verify 3 verbatim quotes & 3 actions before rendering markdown
        verify_verbatim_quotes(quotes, review_map)
        if len(actions) != 3:
            raise PulseValidationError(f"Weekly Pulse requires exact 3 action ideas; got {len(actions)}.")

        # 3. Render one-page markdown & enforce `word_count <= effective_max_words` (auto-tightening loop)
        pulse_md = self._render_pulse_markdown(
            headline=headline,
            total_reviews=total_reviews,
            top_themes=top_themes,
            quotes=quotes,
            actions=actions,
            spikes=spikes,
            compact_level=0,
        )
        wc = count_words(pulse_md)
        tightening_applied = False

        if wc > effective_max_words:
            tightening_applied = True
            # First try optional LLM tightening if online, then deterministic multi-stage tightening
            if self._enable_llm and self._model_router is not None:
                tightened_md, t_tel = await self._try_llm_tighten(
                    pulse_md,
                    max_words=effective_max_words,
                    quotes=quotes,
                    spikes=spikes,
                )
                prompt_tokens += int(t_tel.get("prompt_tokens", 0))
                completion_tokens += int(t_tel.get("completion_tokens", 0))
                if tightened_md and count_words(tightened_md) <= effective_max_words:
                    pulse_md = tightened_md
                    wc = count_words(pulse_md)

            if wc > effective_max_words:
                # Re-slice verbatim quotes to tighter exact substrings (still 100% verbatim in review_map)
                quotes = self._tighten_quotes_verbatim(quotes, review_map=review_map, quote_word_cap=11)
                verify_verbatim_quotes(quotes, review_map)

                for level in (1, 2, 3):
                    pulse_md = self._render_pulse_markdown(
                        headline=headline,
                        total_reviews=total_reviews,
                        top_themes=top_themes,
                        quotes=quotes,
                        actions=actions,
                        spikes=spikes,
                        compact_level=level,
                    )
                    wc = count_words(pulse_md)
                    if wc <= effective_max_words:
                        break

        # Final hard code assertions
        if not (1 <= wc <= effective_max_words):
            raise PulseValidationError(
                f"Weekly Pulse word_count={wc} exceeded hard cap max_words={effective_max_words}."
            )
        verify_verbatim_quotes(quotes, review_map)
        self._assert_zero_pii(pulse_md, quotes, actions, spikes)

        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return WeeklyPulseResult(
            pulse_markdown=pulse_md,
            word_count=wc,
            max_words=effective_max_words,
            top_themes=[t.to_dict() for t in top_themes],
            verbatim_quotes=quotes,
            action_ideas=actions,
            surfaced_faq_spikes=[s.to_dict() for s in spikes],
            emerging_faq_spikes=[s.to_dict() for s in emerging],
            tightening_applied=tightening_applied,
            telemetry={
                "latency_ms": elapsed_ms,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "backend": backend,
            },
        )

    def _select_deterministic_quotes(
        self,
        *,
        top_themes: list[ClusteredTheme],
        all_themes: list[ClusteredTheme],
        review_map: dict[uuid.UUID, ScrubbedPlayStoreReview],
        quote_word_cap: int = 16,
    ) -> list[VerbatimQuote]:
        selected: list[VerbatimQuote] = []
        used_review_ids: set[uuid.UUID] = set()

        # Pass 1: 1 representative review from each of the Top 3 themes
        ordered_themes = [*top_themes, *[t for t in all_themes if t not in top_themes]]
        for theme in ordered_themes:
            if len(selected) >= 3:
                break
            for rev in theme.reviews:
                if rev.id in used_review_ids or rev.id not in review_map:
                    continue
                quote_slice = extract_verbatim_substring(rev.text_scrubbed, max_words=quote_word_cap)
                selected.append(
                    VerbatimQuote(
                        review_id=str(rev.id),
                        text=quote_slice,
                        theme_name=theme.theme_name,
                        rating=rev.rating,
                        review_date=rev.review_date.isoformat(),
                    )
                )
                used_review_ids.add(rev.id)
                break

        # Pass 2: Fill remaining slots from any unused reviews across themes
        if len(selected) < 3:
            for theme in ordered_themes:
                for rev in theme.reviews:
                    if len(selected) >= 3:
                        break
                    if rev.id in used_review_ids or rev.id not in review_map:
                        continue
                    quote_slice = extract_verbatim_substring(rev.text_scrubbed, max_words=quote_word_cap)
                    selected.append(
                        VerbatimQuote(
                            review_id=str(rev.id),
                            text=quote_slice,
                            theme_name=theme.theme_name,
                            rating=rev.rating,
                            review_date=rev.review_date.isoformat(),
                        )
                    )
                    used_review_ids.add(rev.id)
                if len(selected) >= 3:
                    break

        # Pass 3: Edge-case safeguard if the entire uploaded CSV had < 3 total reviews
        all_revs = list(review_map.values())
        idx_cursor = 0
        while len(selected) < 3 and all_revs:
            rev = all_revs[idx_cursor % len(all_revs)]
            idx_cursor += 1
            words = list(re.finditer(r"\S+", rev.text_scrubbed))
            if len(words) > 6 and idx_cursor > 1:
                mid = min(len(words) - 1, 3 * (idx_cursor - 1))
                sub = rev.text_scrubbed[words[mid].start() : words[min(len(words) - 1, mid + 8)].end()]
            else:
                sub = extract_verbatim_substring(rev.text_scrubbed, max_words=quote_word_cap)
            selected.append(
                VerbatimQuote(
                    review_id=str(rev.id),
                    text=sub,
                    theme_name=top_themes[0].theme_name,
                    rating=rev.rating,
                    review_date=rev.review_date.isoformat(),
                )
            )

        return selected[:3]

    @staticmethod
    def _tighten_quotes_verbatim(
        quotes: list[VerbatimQuote],
        *,
        review_map: dict[uuid.UUID, ScrubbedPlayStoreReview],
        quote_word_cap: int = 10,
    ) -> list[VerbatimQuote]:
        tightened: list[VerbatimQuote] = []
        for q in quotes:
            rid = uuid.UUID(q.review_id)
            src = review_map[rid]
            # Slice directly from q.text (which is already a substring of src.text_scrubbed)
            shorter = extract_verbatim_substring(q.text, max_words=quote_word_cap)
            if shorter not in src.text_scrubbed:
                shorter = extract_verbatim_substring(src.text_scrubbed, max_words=quote_word_cap)
            tightened.append(
                VerbatimQuote(
                    review_id=q.review_id,
                    text=shorter,
                    theme_name=q.theme_name,
                    rating=q.rating,
                    review_date=q.review_date,
                )
            )
        return tightened

    def _select_deterministic_actions(
        self,
        *,
        top_themes: list[ClusteredTheme],
        spikes: list[FAQSpikeSignal],
    ) -> list[ActionIdea]:
        actions: list[ActionIdea] = []
        used_titles: set[str] = set()

        for theme in top_themes[:3]:
            primary_bucket = theme.domain_buckets[0] if theme.domain_buckets else "Fees/Charges"
            title, action_desc, owner = _ACTION_BLUEPRINTS.get(
                primary_bucket,
                _ACTION_BLUEPRINTS["Fees/Charges"],
            )
            if title not in used_titles:
                actions.append(
                    ActionIdea(
                        title=title,
                        action=action_desc,
                        owner=owner,
                        theme_name=theme.theme_name,
                    )
                )
                used_titles.add(title)

        # If a high-volume Response Loop FAQ spike exists and <3 actions or to enrich Action 3 when <3 themes
        if spikes and len(actions) < 3:
            top_spike = spikes[0]
            actions.append(
                ActionIdea(
                    title=f"Canonical FAQ Card: {top_spike.canonical_topic_label[:48]}",
                    action=(
                        f"Publish approved Tier-1 Canonical Explainer to deflect {top_spike.question_count_7d}x/wk "
                        f"support queries on {top_spike.canonical_topic_label}."
                    ),
                    owner="Support Knowledge Ops",
                    theme_name=top_themes[0].theme_name,
                )
            )

        for bucket_name, (title, action_desc, owner) in _ACTION_BLUEPRINTS.items():
            if len(actions) >= 3:
                break
            if title in used_titles:
                continue
            actions.append(
                ActionIdea(
                    title=title,
                    action=action_desc,
                    owner=owner,
                    theme_name=bucket_name,
                )
            )
            used_titles.add(title)

        return actions[:3]

    def _render_pulse_markdown(
        self,
        *,
        headline: str,
        total_reviews: int,
        top_themes: list[ClusteredTheme],
        quotes: list[VerbatimQuote],
        actions: list[ActionIdea],
        spikes: list[FAQSpikeSignal],
        compact_level: int = 0,
    ) -> str:
        lines: list[str] = [f"## {headline}"]

        # Top 3 Themes
        lines.append(f"**Top Themes ({total_reviews} reviews):**")
        for idx, th in enumerate(top_themes[:3], start=1):
            if compact_level == 0:
                lines.append(
                    f"{idx}. **{th.theme_name}** ({th.review_count} reviews, {th.pct_of_total}%, avg {th.avg_rating}/5)"
                )
            elif compact_level == 1:
                lines.append(f"{idx}. **{th.theme_name}** ({th.review_count}, {th.pct_of_total}%)")
            else:
                lines.append(f"{idx}. {th.theme_name} ({th.review_count})")

        # Surfaced Response Loop >=5x/week FAQ Spikes
        if spikes:
            max_spikes = 3 if compact_level <= 1 else 2
            spike_parts: list[str] = []
            for sp in spikes[:max_spikes]:
                label = sp.canonical_topic_label if compact_level <= 1 else sp.canonical_topic_label[:42]
                spike_parts.append(f"{label} ({sp.question_count_7d}x/wk, `{sp.canonical_topic_key}`)")
            lines.append("**Support FAQ Spikes (>=5x/wk):** " + "; ".join(spike_parts) + ".")

        # 3 Verbatim User Quotes
        lines.append("**Verbatim Quotes:**")
        for q in quotes:
            short_id = q.review_id[:8]
            lines.append(f'- "{q.text}" (`{short_id}`)')

        # 3 Action Ideas
        lines.append("**Action Ideas:**")
        for idx, act in enumerate(actions, start=1):
            if compact_level == 0:
                lines.append(f"{idx}. **{act.title}:** {act.action}")
            elif compact_level == 1:
                short_act = " ".join(act.action.split()[:12])
                lines.append(f"{idx}. **{act.title}:** {short_act}")
            else:
                short_act = " ".join(act.action.split()[:7])
                lines.append(f"{idx}. {act.title}: {short_act}")

        return "\n".join(lines)

    async def _try_llm_components(
        self,
        *,
        top_themes: list[ClusteredTheme],
        review_map: dict[uuid.UUID, ScrubbedPlayStoreReview],
        spikes: list[FAQSpikeSignal],
        fallback_quotes: list[VerbatimQuote],
        fallback_actions: list[ActionIdea],
    ) -> tuple[list[VerbatimQuote], list[ActionIdea], dict[str, Any]]:
        assert self._model_router is not None
        try:
            candidate_lines: list[str] = []
            for th in top_themes[:3]:
                for r in th.reviews[:3]:
                    candidate_lines.append(
                        f"- review_id={r.id} | theme={th.theme_name} | rating={r.rating} | "
                        f"date={r.review_date.isoformat()} | text={r.text_scrubbed}"
                    )
            spike_lines = [
                f"- {s.canonical_topic_label} ({s.canonical_topic_key}): {s.question_count_7d} questions/7d"
                for s in spikes[:4]
            ]
            user_prompt = (
                "Select 3 verbatim substring quotes (exact character-for-character substrings from `text`) "
                "and propose 3 concise concrete Product & Growth action ideas (<= 16 words each, facts-only, "
                "zero investment advice).\n\n"
                "Candidate Reviews:\n"
                + "\n".join(candidate_lines)
                + "\n\nSurfaced >=5x/wk FAQ Spikes:\n"
                + ("\n".join(spike_lines) if spike_lines else "None")
            )
            system_prompt = (
                "You are a Product Growth Analyst generating structured Weekly Pulse components. "
                "Return JSON: {\"verbatim_quotes\": [{\"review_id\": \"...\", \"text\": \"exact substring\", "
                "\"theme_name\": \"...\"}], \"action_ideas\": [{\"title\": \"...\", \"action\": \"...\", "
                "\"owner\": \"...\", \"theme_name\": \"...\"}]}."
            )
            parsed, tel = await self._model_router.complete_structured(
                "weekly_pulse",
                [{"role": "user", "content": user_prompt}],
                _LLMPulseDraftOutput,
                system_prompt=system_prompt,
            )

            verified_quotes: list[VerbatimQuote] = []
            seen_rids: set[uuid.UUID] = set()
            for q_raw in parsed.verbatim_quotes:
                try:
                    rid = uuid.UUID(str(q_raw.get("review_id", "")))
                except ValueError:
                    continue
                if rid not in review_map or rid in seen_rids:
                    continue
                src_rev = review_map[rid]
                cand_txt = str(q_raw.get("text") or "").strip()
                if cand_txt and cand_txt in src_rev.text_scrubbed:
                    final_q_txt = extract_verbatim_substring(cand_txt, max_words=16)
                else:
                    final_q_txt = extract_verbatim_substring(src_rev.text_scrubbed, max_words=16)
                verified_quotes.append(
                    VerbatimQuote(
                        review_id=str(rid),
                        text=final_q_txt,
                        theme_name=str(q_raw.get("theme_name") or top_themes[0].theme_name),
                        rating=src_rev.rating,
                        review_date=src_rev.review_date.isoformat(),
                    )
                )
                seen_rids.add(rid)
                if len(verified_quotes) == 3:
                    break

            for fb_q in fallback_quotes:
                if len(verified_quotes) >= 3:
                    break
                fb_rid = uuid.UUID(fb_q.review_id)
                if fb_rid not in seen_rids:
                    verified_quotes.append(fb_q)
                    seen_rids.add(fb_rid)

            if len(verified_quotes) != 3:
                verified_quotes = fallback_quotes

            verified_actions: list[ActionIdea] = []
            for a_raw in parsed.action_ideas[:3]:
                t_val = self._firewall.scrub(str(a_raw.get("title") or "").strip()).sanitized_text
                act_val = self._firewall.scrub(str(a_raw.get("action") or "").strip()).sanitized_text
                if len(t_val) >= 4 and len(act_val) >= 8:
                    verified_actions.append(
                        ActionIdea(
                            title=" ".join(t_val.split()[:8]),
                            action=" ".join(act_val.split()[:18]),
                            owner=self._firewall.scrub(
                                str(a_raw.get("owner") or "Product & Growth").strip()
                            ).sanitized_text[:48],
                            theme_name=str(a_raw.get("theme_name") or top_themes[0].theme_name)[:64],
                        )
                    )
            if len(verified_actions) != 3:
                verified_actions = fallback_actions

            return (
                verified_quotes,
                verified_actions,
                {
                    "backend": "model_router",
                    "model": tel.model,
                    "prompt_tokens": tel.prompt_tokens,
                    "completion_tokens": tel.completion_tokens,
                },
            )
        except PIILeakageException:
            raise
        except (ModelRouterError, httpx.HTTPError, ValueError, KeyError, OSError) as exc:
            logger.info(
                "Weekly Pulse LLM unavailable (%s); using deterministic verified pulse components.",
                exc.__class__.__name__,
            )
            return fallback_quotes, fallback_actions, {"backend": "deterministic_pulse"}

    async def _try_llm_tighten(
        self,
        draft_md: str,
        *,
        max_words: int,
        quotes: list[VerbatimQuote],
        spikes: list[FAQSpikeSignal],
    ) -> tuple[str | None, dict[str, Any]]:
        assert self._model_router is not None
        try:
            prompt = (
                f"Tighten this Weekly Pulse Markdown to strictly <= {max_words - 10} words while keeping "
                "every verbatim quote string intact character-for-character, all 3 theme counts, "
                "all surfaced FAQ spikes, and all 3 action ideas:\n\n"
                + draft_md
            )
            parsed, tel = await self._model_router.complete_structured(
                "weekly_pulse",
                [{"role": "user", "content": prompt}],
                _LLMTightenOutput,
                system_prompt="Return JSON: {\"pulse_markdown\": \"...\"}.",
            )
            cand = parsed.pulse_markdown.strip()
            if not cand:
                return None, {}
            # Ensure every verbatim quote and surfaced spike still appears in the tightened markdown
            if not all(q.text in cand for q in quotes):
                return None, {}
            if not all(sp.canonical_topic_key in cand or sp.canonical_topic_label in cand for sp in spikes[:2]):
                return None, {}
            return cand, {
                "prompt_tokens": tel.prompt_tokens,
                "completion_tokens": tel.completion_tokens,
            }
        except PIILeakageException:
            raise
        except (ModelRouterError, httpx.HTTPError, ValueError, KeyError, OSError):
            return None, {}

    def _assert_zero_pii(
        self,
        pulse_markdown: str,
        quotes: list[VerbatimQuote],
        actions: list[ActionIdea],
        spikes: list[FAQSpikeSignal],
    ) -> None:
        surfaces: list[tuple[str, str]] = [("pulse_markdown", pulse_markdown)]
        for idx, q in enumerate(quotes):
            surfaces.append((f"verbatim_quotes[{idx}].text", q.text))
        for idx, a in enumerate(actions):
            surfaces.append((f"action_ideas[{idx}].title", a.title))
            surfaces.append((f"action_ideas[{idx}].action", a.action))
        for idx, sp in enumerate(spikes):
            surfaces.append((f"surfaced_faq_spikes[{idx}].label", sp.canonical_topic_label))

        for field_name, txt in surfaces:
            scan = self._firewall.scan(txt)
            if scan.contains_pii:
                raise PIILeakageException(
                    boundary="weekly_pulse_validator",
                    field_name=field_name,
                    categories=scan.detected_categories,
                )
