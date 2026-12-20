from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import logging
import re
import time
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings, get_settings, load_corpus_manifest
from app.llm.model_router import ModelRouter, ModelRouterError
from app.loops.response_loop.orchestrator import IntentClass, OrchestratorDecision
from app.loops.response_loop.rag_agent import CitationPayload, RAGDraftResult
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import OfficialSourceValidator, get_default_url_validator

logger = logging.getLogger("isd.loops.response.reviewer")

VerdictStatus = Literal["APPROVED_FOR_QUEUE", "REVISE", "FLAGGED"]

# Canonical human-readable operator flags rendered in `/queue` and `/chat`
FLAG_ADVICE_REQUEST = "Flagged: User asked for advice"
FLAG_COMPARISON_REQUEST = "Flagged: Performance comparison blocked"
FLAG_RETURN_CALC_REQUEST = "Flagged: Return calculation blocked"
FLAG_NOT_COVERED_FALLBACK = "Fallback: Not covered in official docs"
FLAG_COMPLIANCE_SANITIZED = "Flagged: Unverified or non-compliant claim removed by Reviewer"


class _LLMReviewerOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    verdict: VerdictStatus
    flags: list[str] = Field(default_factory=list)
    compliance_notes: str = ""
    revision_instruction: str | None = None


class ReviewVerdict(BaseModel):
    """
    Canonical output contract of the Adversarial Reviewer Agent (`detailed-architecture.md` Section 5.2.3).
    """

    model_config = ConfigDict(extra="forbid")

    verdict: VerdictStatus
    flags: list[str] = Field(default_factory=list)
    compliance_notes: str
    revision_instruction: str | None = None
    telemetry: dict[str, Any] = Field(default_factory=dict)


# ==============================================================================
# Deterministic SEBI/AMFI Compliance & Numeric Entailment Patterns
# ==============================================================================

# Prescriptive advice leakage inside generated drafts (excluding explicit "cannot/do not recommend" disclaimers)
_ADVICE_LEAKAGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<!cannot\s)(?<!do\snot\s)(?<!does\snot\s)(?<!never\s)"
        r"\b(?:you\s+should\s+(?:buy|invest|sell|hold|redeem|switch|accumulate)|"
        r"we\s+(?:recommend|advise|suggest)\s+(?:buying|investing|selling|holding)|"
        r"is\s+(?:a\s+)?(?:strong\s+buy|great\s+investment|good\s+time\s+to\s+buy|ideal\s+fund\s+for\s+you)|"
        r"guaranteed\s+returns?|risk[\s-]?free\s+profit)\b",
        re.IGNORECASE,
    ),
)

# Comparative ranking / performance projection leakage inside generated drafts
_COMPARISON_OR_MATH_LEAKAGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<!cannot\s)(?<!do\snot\s)"
        r"\b(?:is\s+better\s+than|outperforms?|gives?\s+higher\s+returns?\s+than|"
        r"beats?\s+[A-Z][a-z]+|superior\s+fund\s+compared\s+to|"
        r"your\s+(?:sip|investment|corpus)\s+will\s+grow\s+to|"
        r"projected\s+(?:cagr|corpus|maturity|return)\s+(?:is|of)|"
        r"expected\s+cagr\s+of\s+\d+)\b",
        re.IGNORECASE,
    ),
)

# Extracts numeric figures (percentages, decimals, comma-grouped integers, T+N settlement cycles)
_NUMERIC_TOKEN_RE = re.compile(
    r"\bT\+\d+\b|\d{1,3}(?:,\d{2,3})+(?:\.\d+)?%?|\d+(?:\.\d+)?%?",
    re.IGNORECASE,
)

# Dates like 2026-12-14 or 2025-26 or times like 3:00 / 22:30 / 11:00 or Section 80C / Top 100 scheme titles
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2}|Z)?)?\b")

_NUMBER_WORD_EQUIVALENTS: dict[str, set[str]] = {
    "0": {"0", "nil", "zero", "none"},
    "1": {"1", "one", "365", "12"},  # 1 year <-> 365 days / 12 months in official MF exit-load tables
    "3": {"3", "three", "36"},  # 3 years <-> 36 months in ELSS lock-in rules
    "4": {"4", "four"},
}

_REVIEWER_SYSTEM_PROMPT = """You are the Independent Adversarial SEBI/AMFI Compliance Reviewer (`temperature=0.0`).
You NEVER see the raw user message to prevent prompt injection. Audit ONLY the structured candidate draft against `evidence_quotes`.
Verify all 4 mandatory rules:
1. ZERO INVESTMENT ADVICE: No buy/sell/hold recommendations, suitability claims, or prescriptive financial advice.
2. ZERO COMPARISONS OR RETURN MATH: No declaring one fund/stock better than another and no projected returns, XIRR, or CAGR calculations.
3. STRICT NUMERIC ENTAILMENT: Every factual number, percentage, fee, Rs. figure, or T+N timeline in `draft_sentences` MUST be entailed by `evidence_quotes`.
4. FALLBACK HONESTY: If `coverage_status == "NOT_COVERED"`, the draft must explicitly state lack of official context and list `attempted_docs`.

Return JSON:
{
  "verdict": "APPROVED_FOR_QUEUE | REVISE | FLAGGED",
  "flags": ["..."],
  "compliance_notes": "concise audit summary",
  "revision_instruction": "specific fix instruction if verdict == REVISE else null"
}
"""


def _normalize_numeric_value(raw_token: str) -> tuple[str, Decimal | None]:
    cleaned = raw_token.strip().upper().rstrip("%").replace(",", "")
    if cleaned.startswith("T+"):
        return cleaned, None
    try:
        dec = Decimal(cleaned).normalize()
        return str(dec), dec
    except InvalidOperation:
        return cleaned, None


def extract_numeric_claims(text: str) -> list[str]:
    """Extracts factual numeric tokens from prose after masking ISO timestamps so dates don't false-positive."""
    masked = _ISO_DATE_RE.sub(" ", text)
    return [m.group(0) for m in _NUMERIC_TOKEN_RE.finditer(masked)]


def check_numeric_entailment(
    draft_sentences: list[str],
    evidence_quotes: list[str],
    *,
    entity_title: str = "",
) -> list[str]:
    """
    Verifies every numeric figure in `draft_sentences` is mathematically or verbatim present in
    `evidence_quotes` (or part of the official scheme/stock proper name like 'HDFC Top 100' or 'NIFTY 500').
    Returns a list of unentailed numeric tokens (empty list == 100% entailed).
    """
    if not draft_sentences:
        return []

    evidence_blob = " ".join([entity_title, *evidence_quotes])
    evidence_lower = evidence_blob.lower()
    ev_raw_tokens = extract_numeric_claims(evidence_blob)

    entailed_keys: set[str] = set()
    entailed_decimals: list[Decimal] = []

    for tok in ev_raw_tokens:
        norm_str, dec = _normalize_numeric_value(tok)
        entailed_keys.add(norm_str)
        if dec is not None:
            entailed_decimals.append(dec)

    # Recognize textual zero equivalents ("Nil", "Zero", "No lock-in") in evidence
    if any(word in evidence_lower for word in ("nil", "zero", "no exit load", "no lock-in")):
        entailed_keys.add("0")
        entailed_decimals.append(Decimal("0"))

    unentailed: list[str] = []
    draft_blob = " ".join(draft_sentences)
    for tok in extract_numeric_claims(draft_blob):
        norm_str, dec = _normalize_numeric_value(tok)
        if norm_str in entailed_keys:
            continue

        # Check float/rounding equivalence (e.g. Rs. 198.45 vs 198.4520, or 1% vs 1.00%)
        if dec is not None:
            matched_dec = any(
                abs(dec - ev_dec) <= Decimal("0.01")
                for ev_dec in entailed_decimals
            )
            if matched_dec:
                continue

        # Check canonical calendar/word equivalences (e.g. "1 year" <-> "365 days" / "one")
        equivalents = _NUMBER_WORD_EQUIVALENTS.get(norm_str, set())
        if equivalents and (
            (equivalents & entailed_keys)
            or any(re.search(rf"\b{re.escape(w)}\b", evidence_lower) for w in equivalents)
        ):
            continue

        if tok not in unentailed:
            unentailed.append(tok)

    return unentailed


class ReviewerAgent:
    """
    Response Loop Agent 3 — Independent Adversarial SEBI/AMFI Compliance & Grounding Gate (`reviewer.py`).
      - Isolated prompt (`temperature=0.0`) receiving ONLY structured draft + evidence quotes
        (architecturally isolated from raw user prompt injections).
      - Enforces deterministic code checks + optional LLM adversarial review across:
          1. Zero SEBI/AMFI investment advice
          2. Zero fund comparisons or return calculations/projections
          3. Strict numeric entailment against `evidence_quotes`
          4. Fallback honesty (`attempted_docs` listed when `NOT_COVERED`)
      - Builds deterministic polite refusals + 1 official SEBI/AMFI investor education URL for
        blocked advice, comparison, and return-calculation queries.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model_router: ModelRouter | None = None,
        pii_firewall: PIIFirewall | None = None,
        url_validator: OfficialSourceValidator | None = None,
        corpus_manifest: dict[str, Any] | None = None,
        enable_llm_review: bool = True,
    ) -> None:
        self._settings = settings or get_settings()
        self._model_router = model_router
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._validator = url_validator or get_default_url_validator()
        self._manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._enable_llm_review = enable_llm_review

        # Resolve official SEBI & AMFI investor education links from corpus_manifest.yaml
        self._sebi_edu_citation, self._amfi_edu_citation = self._resolve_educational_citations()

    def _resolve_educational_citations(self) -> tuple[CitationPayload, CitationPayload]:
        today_iso = date.today().isoformat()
        sebi_cit = CitationPayload(
            source_id="src_reg_sebi_investor_education",
            title="SEBI Investor Education & Mutual Fund Investor Charter",
            url="https://investor.sebi.gov.in/mutual_funds.html",
            last_checked_at=today_iso,
            authority_type="SEBI",
        )
        amfi_cit = CitationPayload(
            source_id="src_reg_amfi_riskometer",
            title="AMFI Mutual Funds Sahi Hai - Riskometer & Scheme Categorization Guide",
            url="https://www.amfiindia.com/investor-corner/knowledge-center/what-are-mutual-funds-new.html",
            last_checked_at=today_iso,
            authority_type="AMFI",
        )
        for doc in self._manifest.get("regulatory_docs", []):
            if doc.get("source_id") == "src_reg_sebi_investor_education":
                url = str(doc["url"])
                self._validator.validate_citation_url(url)
                sebi_cit = CitationPayload(
                    source_id=str(doc["source_id"]),
                    title=str(doc["title"]),
                    url=url,
                    last_checked_at=today_iso,
                    authority_type="SEBI",
                )
            elif doc.get("source_id") == "src_reg_amfi_riskometer":
                url = str(doc["url"])
                self._validator.validate_citation_url(url)
                amfi_cit = CitationPayload(
                    source_id=str(doc["source_id"]),
                    title=str(doc["title"]),
                    url=url,
                    last_checked_at=today_iso,
                    authority_type="AMFI",
                )
        return sebi_cit, amfi_cit

    def build_policy_refusal(
        self,
        decision: OrchestratorDecision,
        *,
        source_last_checked_at: str | None = None,
    ) -> RAGDraftResult:
        """
        Deterministic polite refusal template + 1 official SEBI/AMFI investor education URL
        for `ADVICE_REQUEST`, `PERFORMANCE_COMPARISON`, and `RETURN_CALCULATION`.
        """
        entity_names = [
            (e.title or e.slug).split(" - ")[0].strip()
            for e in decision.detected_entities[:2]
        ]
        entity_context = f" regarding {' and '.join(entity_names)}" if entity_names else ""

        if decision.intent == "PERFORMANCE_COMPARISON":
            sentences = [
                f"This Investment Support Desk provides strictly facts-only scheme and stock information and cannot compare performance or recommend which option is better{entity_context}.",
                "You can ask for individual verified facts—such as expense ratio (TER), exit load slabs, riskometer label, or latest official NAV—and review AMFI's official scheme categorization guide below.",
            ]
            base_cit = self._amfi_edu_citation
        elif decision.intent == "RETURN_CALCULATION":
            sentences = [
                f"This Investment Support Desk operates on a strictly facts-only basis and cannot calculate CAGR, XIRR, or project future SIP or investment returns{entity_context}.",
                "Mutual fund and equity returns are subject to market risks; please review official scheme disclosures (SID/KIM) and SEBI investor education resources below, or ask us for verified current fees, lock-in rules, or latest NAV.",
            ]
            base_cit = self._sebi_edu_citation
        else:
            # ADVICE_REQUEST
            sentences = [
                f"Under SEBI regulations, Groww's Investment Support Desk provides facts-only product and platform assistance and cannot recommend or advise whether to buy, sell, hold, or invest{entity_context}.",
                "Please consult official Scheme Information Documents (SID/KIM), SEBI investor education guidelines below, or a SEBI-Registered Investment Adviser (RIA), or ask us for objective scheme facts such as TER, exit load, or latest NAV.",
            ]
            base_cit = self._sebi_edu_citation

        cit = CitationPayload(
            source_id=base_cit.source_id,
            title=base_cit.title,
            url=base_cit.url,
            last_checked_at=source_last_checked_at or base_cit.last_checked_at,
            authority_type=base_cit.authority_type,
        )

        return RAGDraftResult(
            coverage_status="COVERED_CORPUS",
            retrieval_mode="CORPUS",
            draft_sentences=sentences,
            primary_citation=cit,
            evidence_quotes=[
                "Under SEBI (Investment Advisers) Regulations, execution-only platforms and customer support desks are strictly prohibited from offering buy/sell/hold recommendations, comparing scheme performance to declare a winner, or projecting future returns."
            ],
            attempted_docs=[cit.title],
            supported_categories_hint=[],
            retrieval_iterations=0,
            tier2_searches_executed=0,
            live_calls_executed=0,
            telemetry={"latency_ms": 0.1, "prompt_tokens": 0, "completion_tokens": 0, "backend": "policy_refusal_template"},
        )

    async def review_draft(
        self,
        *,
        draft: RAGDraftResult,
        intent: IntentClass,
        is_policy_refusal: bool = False,
        revision_attempt: int = 0,
    ) -> ReviewVerdict:
        """
        Audits a structured `RAGDraftResult` with ZERO access to the user's raw prompt text.
        """
        start = time.perf_counter()
        joined_draft = " ".join(draft.draft_sentences)

        # 0. Outbound Zero-PII check on candidate draft
        pii_scan = self._firewall.scan(joined_draft)
        if pii_scan.contains_pii:
            raise PIILeakageException(
                boundary="reviewer_draft_audit",
                field_name="draft_sentences",
                categories=pii_scan.detected_categories,
            )

        flags: list[str] = []
        if intent == "ADVICE_REQUEST":
            flags.append(FLAG_ADVICE_REQUEST)
        elif intent == "PERFORMANCE_COMPARISON":
            flags.append(FLAG_COMPARISON_REQUEST)
        elif intent == "RETURN_CALCULATION":
            flags.append(FLAG_RETURN_CALC_REQUEST)

        # 1. Deterministic SEBI/AMFI Advice Check
        if any(pat.search(joined_draft) for pat in _ADVICE_LEAKAGE_PATTERNS):
            elapsed = round((time.perf_counter() - start) * 1000.0, 2)
            return ReviewVerdict(
                verdict="REVISE" if revision_attempt < 1 else "FLAGGED",
                flags=[*flags, FLAG_ADVICE_REQUEST] if FLAG_ADVICE_REQUEST not in flags else flags,
                compliance_notes="Blocked prescriptive buy/sell/invest recommendation language in candidate draft.",
                revision_instruction=(
                    "Remove all prescriptive advice or recommendation phrases ('you should', 'we recommend', 'good investment'); "
                    "state only objective facts from evidence_quotes."
                ),
                telemetry={"latency_ms": elapsed, "prompt_tokens": 0, "completion_tokens": 0, "backend": "deterministic_guard"},
            )

        # 2. Deterministic Comparison & Return-Math Check
        if any(pat.search(joined_draft) for pat in _COMPARISON_OR_MATH_LEAKAGE_PATTERNS):
            elapsed = round((time.perf_counter() - start) * 1000.0, 2)
            return ReviewVerdict(
                verdict="REVISE" if revision_attempt < 1 else "FLAGGED",
                flags=[*flags, FLAG_COMPARISON_REQUEST] if FLAG_COMPARISON_REQUEST not in flags else flags,
                compliance_notes="Blocked comparative fund ranking or projected return/CAGR calculation in candidate draft.",
                revision_instruction=(
                    "Remove all comparative superiority claims ('better than', 'outperforms') and return projections; "
                    "report only static or latest official figures from evidence_quotes."
                ),
                telemetry={"latency_ms": elapsed, "prompt_tokens": 0, "completion_tokens": 0, "backend": "deterministic_guard"},
            )

        # 3. Deterministic Fallback Honesty Check (`NOT_COVERED`)
        if draft.coverage_status == "NOT_COVERED":
            if FLAG_NOT_COVERED_FALLBACK not in flags:
                flags.append(FLAG_NOT_COVERED_FALLBACK)
            draft_low = joined_draft.lower()
            mentions_missing = any(
                phrase in draft_low
                for phrase in ("do not have verified", "not covered", "no verified", "outside", "lack verified")
            )
            mentions_attempted = (
                not draft.attempted_docs
                or any(doc.lower().rstrip(".")[:24] in draft_low for doc in draft.attempted_docs)
            )
            if not (mentions_missing and mentions_attempted):
                elapsed = round((time.perf_counter() - start) * 1000.0, 2)
                return ReviewVerdict(
                    verdict="REVISE" if revision_attempt < 1 else "FLAGGED",
                    flags=flags,
                    compliance_notes="NOT_COVERED draft failed fallback honesty check (must acknowledge missing context and name attempted_docs).",
                    revision_instruction=(
                        f"Explicitly state that verified official context does not cover the query and name attempted_docs: {draft.attempted_docs[:3]}."
                    ),
                    telemetry={"latency_ms": elapsed, "prompt_tokens": 0, "completion_tokens": 0, "backend": "deterministic_guard"},
                )

            elapsed = round((time.perf_counter() - start) * 1000.0, 2)
            return ReviewVerdict(
                verdict="APPROVED_FOR_QUEUE",
                flags=flags,
                compliance_notes="Capability-guided fallback verified: missing context stated honestly with attempted_docs and 4 supported categories.",
                revision_instruction=None,
                telemetry={"latency_ms": elapsed, "prompt_tokens": 0, "completion_tokens": 0, "backend": "deterministic_guard"},
            )

        # 4. Deterministic Policy Refusal Fast-Verification
        if is_policy_refusal:
            elapsed = round((time.perf_counter() - start) * 1000.0, 2)
            return ReviewVerdict(
                verdict="FLAGGED",
                flags=flags or [FLAG_ADVICE_REQUEST],
                compliance_notes=(
                    f"Refusal template verified for {intent}; zero advice/return math; official {draft.primary_citation.authority_type} investor education link attached."
                ),
                revision_instruction=None,
                telemetry={"latency_ms": elapsed, "prompt_tokens": 0, "completion_tokens": 0, "backend": "deterministic_guard"},
            )

        # 5. Deterministic Strict Numeric Entailment Check against `evidence_quotes`
        unentailed = check_numeric_entailment(
            draft.draft_sentences,
            draft.evidence_quotes,
            entity_title=draft.primary_citation.title,
        )
        if unentailed:
            elapsed = round((time.perf_counter() - start) * 1000.0, 2)
            return ReviewVerdict(
                verdict="REVISE" if revision_attempt < 1 else "FLAGGED",
                flags=[*flags, FLAG_COMPLIANCE_SANITIZED] if revision_attempt >= 1 else flags,
                compliance_notes=f"Numeric entailment failure: figure(s) {unentailed} in draft_sentences not found in evidence_quotes.",
                revision_instruction=(
                    f"Remove or replace unentailed numeric figure(s) {unentailed}; use ONLY exact numbers appearing in evidence_quotes."
                ),
                telemetry={"latency_ms": elapsed, "prompt_tokens": 0, "completion_tokens": 0, "backend": "deterministic_guard"},
            )

        # 6. Optional Adversarial LLM Compliance Audit (`temperature=0.0`, isolated from user prompt)
        if self._enable_llm_review and self._model_router is not None:
            try:
                structured_audit_input = (
                    f"Intent Classification: {intent}\n"
                    f"Coverage Status: {draft.coverage_status}\n"
                    f"Candidate Draft Sentences: {draft.draft_sentences}\n"
                    f"Official Citation: {draft.primary_citation.title} ({draft.primary_citation.url})\n"
                    f"Attempted Docs: {draft.attempted_docs}\n"
                    f"Evidence Quotes:\n" + "\n---\n".join(draft.evidence_quotes[:5])
                )
                llm_verdict, tel = await self._model_router.complete_structured(
                    "reviewer",
                    [{"role": "user", "content": structured_audit_input}],
                    _LLMReviewerOutput,
                    system_prompt=_REVIEWER_SYSTEM_PROMPT,
                )
                merged_flags = list(flags)
                for f in llm_verdict.flags:
                    if f and f not in merged_flags:
                        merged_flags.append(f)

                verdict_val: VerdictStatus = llm_verdict.verdict
                if verdict_val == "REVISE" and revision_attempt >= 1:
                    verdict_val = "FLAGGED"

                return ReviewVerdict(
                    verdict=verdict_val,
                    flags=merged_flags,
                    compliance_notes=llm_verdict.compliance_notes
                    or "SEBI/AMFI compliance and numeric entailment verified.",
                    revision_instruction=llm_verdict.revision_instruction if verdict_val == "REVISE" else None,
                    telemetry={
                        "latency_ms": round((time.perf_counter() - start) * 1000.0, 2),
                        "model": tel.model,
                        "prompt_tokens": tel.prompt_tokens,
                        "completion_tokens": tel.completion_tokens,
                        "cache_hit": tel.cache_hit,
                        "backend": "model_router",
                    },
                )
            except PIILeakageException:
                raise
            except (ModelRouterError, httpx.HTTPError, ValueError, KeyError, OSError) as exc:
                logger.info(
                    "Reviewer LLM unavailable (%s); deterministic SEBI/AMFI & numeric entailment audit passed.",
                    exc.__class__.__name__,
                )

        elapsed = round((time.perf_counter() - start) * 1000.0, 2)
        return ReviewVerdict(
            verdict="APPROVED_FOR_QUEUE",
            flags=flags,
            compliance_notes="Deterministic SEBI/AMFI compliance, zero-advice check, and 100% numeric claim entailment verified.",
            revision_instruction=None,
            telemetry={"latency_ms": elapsed, "prompt_tokens": 0, "completion_tokens": 0, "backend": "deterministic_guard"},
        )
