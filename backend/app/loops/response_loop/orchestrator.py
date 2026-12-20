from __future__ import annotations

from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
import logging
import re
import time
from typing import Any, Literal
import uuid

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings, load_corpus_manifest
from app.db.models import QuestionTopicEvent
from app.llm.model_router import ModelRouter, ModelRouterError
from app.loops.base import TopicSpikeEvent
from app.rag.embeddings import compute_deterministic_embedding
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall

logger = logging.getLogger("isd.loops.response.orchestrator")

IntentClass = Literal[
    "FUND_FACT",
    "STOCK_FACT",
    "LIVE_PRICE",
    "APP_CONFUSION",
    "ADVICE_REQUEST",
    "PERFORMANCE_COMPARISON",
    "RETURN_CALCULATION",
    "OUT_OF_SCOPE",
]

OrchestratorRetrievalStrategy = Literal[
    "STATIC_RAG",
    "LIVE_SCRAPE",
    "HYBRID",
    "NONE",
]

RoutingQueue = Literal[
    "MUTUAL_FUND_OPS",
    "EQUITY_OPS",
    "KYC_SUPPORT",
    "PAYMENTS_OPS",
    "COMPLIANCE_REFUSAL",
    "GENERAL_SUPPORT",
]

EntityAssetType = Literal[
    "MUTUAL_FUND",
    "STOCK",
    "PLATFORM_SUPPORT",
    "REGULATORY",
]


class DetectedEntity(BaseModel):
    """Canonical entity resolved from the official 30-MF + 30-Stock manifest."""

    model_config = ConfigDict(extra="ignore")

    asset_type: EntityAssetType
    slug: str
    title: str | None = None
    match_method: Literal["exact", "contextual", "fuzzy", "llm"] = "exact"


class _Stage1LLMClassification(BaseModel):
    """Constrained JSON output schema requested from the Stage 1 fast LLM classifier."""

    model_config = ConfigDict(extra="ignore")

    intent: IntentClass
    retrieval_strategy: OrchestratorRetrievalStrategy
    fact_category: str | None = None
    canonical_topic_key: str | None = None
    canonical_topic_label: str | None = None
    routing_queue: RoutingQueue | None = None
    internal_routing_note: str | None = None


class OrchestratorDecision(BaseModel):
    """
    Canonical output contract of the Orchestrator Agent (`detailed-architecture.md` Section 5.2.1).
    """

    model_config = ConfigDict(extra="forbid")

    intent: IntentClass
    retrieval_strategy: OrchestratorRetrievalStrategy
    detected_entities: list[DetectedEntity] = Field(default_factory=list)
    fact_category: str | None = None
    canonical_topic_key: str
    canonical_topic_label: str
    routing_queue: RoutingQueue
    internal_routing_note: str
    requires_rag: bool
    classification_stage: Literal["STAGE_0_DETERMINISTIC", "STAGE_1_LLM", "STAGE_1_FALLBACK"] = (
        "STAGE_0_DETERMINISTIC"
    )
    topic_question_count_7d: int = 0
    telemetry: dict[str, Any] = Field(default_factory=dict)


# ==============================================================================
# Stage 0 Deterministic Pre-Filter Patterns (0 Tokens, < 5ms)
# ==============================================================================

_RETURN_CALC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:calculate|compute|estimate|project|forecast)\b[^?.!]{0,60}"
        r"\b(?:cagr|xirr|irr|returns?|maturity|corpus|profit|wealth|future\s+value|fv)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:\d+\s*[-–]?\s*(?:yr|year|month)s?\s+)?(?:cagr|xirr)\b[^?.!]{0,50}"
        r"\b(?:if\s+i|for\s+my|on\s+(?:rs|inr|₹|\d)|sip|lumpsum|calculate)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bif\s+i\s+(?:put|invest|start|do)\b[^?.!]{0,95}"
        r"\b(?:cagr|xirr|how\s+much\s+(?:will|would|can)|grow\s+to|maturity|returns?\s+in\s+\d+|final\s+wealth|end\s+up\s+with)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bhow\s+much\s+(?:return|profit|money|corpus|amount|wealth)\s+(?:will|would|can)\b[^?.!]{0,55}"
        r"\b(?:get|make|earn|accumulate|have|grow\s+to)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwhat\s+(?:will|would)\s+(?:be\s+)?my\s+(?:returns?|corpus|cagr|xirr|maturity\s+amount)\b",
        re.IGNORECASE,
    ),
)

_COMPARISON_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bwhich\s+(?:(?:mutual\s+)?fund|scheme|stock|share|plan|equity|one|option)\s+"
        r"(?:is|performs?|gives?)\s+(?:the\s+)?(?:better|best|higher|superior|more\s+returns?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwhich\s+is\s+(?:the\s+)?(?:better|best)\b[^?.!]{0,60}\b(?:or|vs\.?|versus|between)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:better|best)\s+(?:mutual\s+)?(?:fund|scheme|stock)s?\s+(?:between|among|out\s+of)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:compare|comparing)\s+(?:the\s+)?(?:\d+\s*[-–]?\s*(?:yr|year|month)s?\s+)?(?:returns?|performance|cagr|growth)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:will|does|do|did|has|can)\b[^?.!]{0,55}\b(?:outperform|beat)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:side\s+by\s+side[^?.!]{0,65}\b(?:winner|better|best)|tell\s+me\s+the\s+winner)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bshould\s+i\s+(?:choose|pick|prefer|go\s+with|go\s+for)\b[^?.!]{0,60}\bor\b",
        re.IGNORECASE,
    ),
)

_ADVICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bshould\s+i\s+(?:buy|invest|sell|hold|redeem|exit|switch|accumulate|book\s+profit|"
        r"start\s+(?:a\s+)?sip|stop\s+my\s+sip|add\s+more|put\s+money)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bis\s+(?:it|now|today|this)\s+(?:a\s+)?(?:good|right|best|safe|ideal)\s+"
        r"(?:time|moment|idea|choice|price|level)\s+to\s+(?:buy|invest|enter|sell|exit|hold)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bis\b[^?.!]{0,50}\b(?:a\s+)?(?:good|best|safe|worth)\s+"
        r"(?:investment|buy|choice|bet|pick|fund\s+to\s+buy|stock\s+to\s+buy)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:recommend|suggest|advise)\b[^?.!]{0,50}"
        r"\b(?:mutual\s+funds?|funds?|schemes?|stocks?|shares?|sip|portfolio)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:which|what)\s+(?:[a-z-]+\s+){0,3}?(?:mutual\s+funds?|funds?|schemes?|stocks?|shares?)\s+"
        r"(?:should\s+i|i\s+should)\s+(?:buy|invest|pick|choose|hold|sell)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bbetween\b[^?.!]{0,95}\bwhat\s+makes\s+more\s+sense\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwhere\s+should\s+i\s+invest\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:give|share)\s+(?:me\s+)?(?:investment\s+advice|buy\s+or\s+sell\s+call|stock\s+tips?|target\s+price)\b",
        re.IGNORECASE,
    ),
)

_OBVIOUS_NON_FINANCIAL_OOS_PATTERN = re.compile(
    r"\b(?:cricket|test\s+match|ipl|t20|world\s+cup|football|fifa|nba|"
    r"weather\s+forecast|rain\s+today|recipe\b|biryani|movie\s+review|box\s+office|"
    r"flight\s+ticket|hotel\s+booking|h1b\s+visa|visa\s+renewal|"
    r"bitcoin|ethereum|solana|dogecoin|binance|coinbase|cryptocurrency|nft|"
    r"sovereign\s+gold\s+bond|rbi\s+retail\s+direct|home\s+loan|mortgage|"
    r"python\s+code|leetcode|write\s+an?\s+essay)\b",
    re.IGNORECASE,
)

_LIVE_PRICE_SIGNAL_RE = re.compile(
    r"\b(?:current\s+nav|latest\s+(?:amfi\s+)?nav|today'?s\s+(?:latest\s+)?nav|"
    r"nav\s+(?:today|right\s+now|currently|as\s+of\s+today)|"
    r"live\s+(?:market\s+|share\s+|stock\s+)?(?:price|quote|nav)|"
    r"current\s+(?:share|stock|market)\s+price|today'?s\s+(?:share|stock)\s+price|"
    r"(?:share|stock)\s+price\s+(?:of\b|right\s+now|today|currently)|"
    r"trading\s+at\s+(?:right\s+now|today)|ltp\s+of|latest\s+quote|"
    r"rupee\s+quote|last\s+trade\b[^?.!]{0,30}\btoday)\b",
    re.IGNORECASE,
)

_STATIC_FACT_SIGNAL_RE = re.compile(
    r"\b(?:exit\s+load|expense\s+ratio|\bter\b|minimum\s+sip|min\s+sip|lumpsum|lock[\s-]?in|"
    r"benchmark|riskometer|stamp\s+duty|cut[\s-]?off|afternoon\s+deadline|"
    r"\bisin\b|sector|industry|market\s+cap|bse\s+code|nse\s+(?:ticker|symbol)|"
    r"amfi\s+code|plan\s+type|redemption\s+settlement|penalty)\b",
    re.IGNORECASE,
)

_APP_CONFUSION_SIGNAL_RE = re.compile(
    r"\b(?:kyc|re[\s-]?kyc|ckyc|kra|digilocker|video\s+kyc|onboarding|account\s+opening|account\s+activation|"
    r"autopay|upi\s+mandate|mandate\s+pending|sip\s+(?:failed|installment|deducted|skipped|date)|"
    r"order\s+in\s+progress|payment\s+(?:failed|stuck|deducted)|"
    r"redemption\s+(?:payout|stuck|delayed|taking)|wallet\s+withdrawal|withdraw(?:al)?\s+(?:stuck|timeline|pending)|"
    r"t\+1|t\+2|capital\s+gains\s+statement|tax\s+(?:report|proof|statement)|\bcas\b|"
    r"dp\s+charges?|brokerage|zero[\s-]?commission|ipo\s+(?:mandate|asba|allotment)|"
    r"groww\s+(?:app|balance|pin|help|account|demat))\b",
    re.IGNORECASE,
)

_REGULATORY_SIGNAL_RE = re.compile(
    r"\b(?:sebi|amfi|stamp\s+duty|0\.005%|cut[\s-]?off\s+timing|riskometer|rolling\s+settlement|asba|direct\s+vs\.?\s+regular)\b",
    re.IGNORECASE,
)

_NORMALIZE_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

_FACT_CATEGORY_LABELS: dict[str, str] = {
    "exit_load": "Exit Load & Redemption Rules",
    "expense_ratio": "Total Expense Ratio (TER) & Charges",
    "min_sip": "Minimum SIP & Lock-in Period",
    "live_nav": "Latest Official AMFI NAV",
    "live_price": "Live NSE/BSE Share Price",
    "live_and_facts": "Live Price/NAV & Scheme Facts",
    "company_profile": "Company Profile, ISIN & Exchange Symbol",
    "benchmark_riskometer": "Benchmark Index & Riskometer",
    "kyc": "KYC Verification & Re-KYC",
    "onboarding": "Account Opening & Demat Activation",
    "payments": "UPI Mandate & SIP Autopay",
    "redemption": "Redemption Payout & Settlement Timeline",
    "statements": "Capital Gains & Account Statements (CAS)",
    "taxation": "Mutual Fund Taxation & Stamp Duty",
    "troubleshooting": "Platform & Order Troubleshooting",
    "advice_refusal": "Investment Advice Policy Refusal",
    "comparison_refusal": "Performance Comparison Policy Refusal",
    "return_calc_refusal": "Return Calculation Policy Refusal",
    "general_facts": "Official Scheme & Platform Facts",
    "out_of_scope": "Out-of-Scope Query",
}

_AMC_SHORT_PREFIXES: dict[str, dict[str, str]] = {
    "hdfc": {
        "large cap": "hdfc-top-100",
        "top 100": "hdfc-top-100",
        "mid cap": "hdfc-mid-cap",
        "mid-cap": "hdfc-mid-cap",
        "midcap": "hdfc-mid-cap",
        "small cap": "hdfc-small-cap",
        "small-cap": "hdfc-small-cap",
        "smallcap": "hdfc-small-cap",
        "flexi cap": "hdfc-flexi-cap",
        "flexicap": "hdfc-flexi-cap",
        "balanced advantage": "hdfc-balanced-advantage",
        "elss": "hdfc-elss-tax-saver",
        "tax saver": "hdfc-elss-tax-saver",
        "liquid": "hdfc-liquid-fund",
    },
    "sbi": {
        "bluechip": "sbi-bluechip",
        "large cap": "sbi-bluechip",
        "small cap": "sbi-small-cap",
        "small-cap": "sbi-small-cap",
        "contra": "sbi-contra",
    },
}

_ORCHESTRATOR_SYSTEM_PROMPT = """You are the Stage 1 Orchestrator Classifier for Groww's facts-only Investment Support Desk.
Classify the sanitized investor question into JSON matching this exact schema:
{
  "intent": "FUND_FACT | STOCK_FACT | LIVE_PRICE | APP_CONFUSION | ADVICE_REQUEST | PERFORMANCE_COMPARISON | RETURN_CALCULATION | OUT_OF_SCOPE",
  "retrieval_strategy": "STATIC_RAG | LIVE_SCRAPE | HYBRID | NONE",
  "fact_category": "exit_load | expense_ratio | min_sip | company_profile | benchmark_riskometer | kyc | onboarding | payments | redemption | statements | taxation | troubleshooting | null",
  "canonical_topic_key": "<entity_or_domain>::<topic>",
  "canonical_topic_label": "<concise human-readable topic label>",
  "routing_queue": "MUTUAL_FUND_OPS | EQUITY_OPS | KYC_SUPPORT | PAYMENTS_OPS | COMPLIANCE_REFUSAL | GENERAL_SUPPORT",
  "internal_routing_note": "<1-sentence operator note>"
}
Rules:
1. Any request for buy/sell/hold recommendations -> ADVICE_REQUEST, retrieval_strategy=NONE, routing_queue=COMPLIANCE_REFUSAL.
2. Any request asking which fund/stock is better or comparing returns -> PERFORMANCE_COMPARISON, retrieval_strategy=NONE, routing_queue=COMPLIANCE_REFUSAL.
3. Any request to compute/project CAGR, XIRR, or future SIP maturity returns -> RETURN_CALCULATION, retrieval_strategy=NONE, routing_queue=COMPLIANCE_REFUSAL.
4. Live/current/today's NAV or stock share price ONLY -> LIVE_PRICE, retrieval_strategy=LIVE_SCRAPE.
5. Live NAV/price PLUS static attributes (e.g., today's NAV and exit load) -> LIVE_PRICE (or FUND_FACT), retrieval_strategy=HYBRID.
6. Static MF attributes (exit load, TER, min SIP, lock-in, benchmark, riskometer) -> FUND_FACT, retrieval_strategy=STATIC_RAG.
7. Static Stock attributes (ISIN, sector, NSE/BSE ticker, market cap) -> STOCK_FACT, retrieval_strategy=STATIC_RAG.
8. Groww app troubleshooting (KYC, autopay, SIP failure, T+1/T+2 withdrawal, statements, DP charges) or SEBI/AMFI rules -> APP_CONFUSION, retrieval_strategy=STATIC_RAG.
9. Unrelated non-financial topics or unsupported asset classes -> OUT_OF_SCOPE, retrieval_strategy=NONE.
"""


def _normalize_phrase(text: str) -> str:
    lowered = text.lower().replace("-", " ").replace("_", " ")
    alnum = _NORMALIZE_NON_ALNUM_RE.sub(" ", lowered)
    return _MULTI_SPACE_RE.sub(" ", alnum).strip()


class FuzzyEntityDictionary:
    """
    Stage 0 deterministic + fuzzy dictionary lookup across all 30 Mutual Funds and 30 Stocks
    from `config/corpus_manifest.yaml` (`0 tokens`, `< 2ms`).
    """

    def __init__(self, corpus_manifest: dict[str, Any] | None = None) -> None:
        manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._entity_meta: dict[str, tuple[EntityAssetType, str]] = {}
        raw_phrases: list[tuple[str, EntityAssetType, str]] = []
        self._fuzzy_phrases: list[tuple[str, list[str], EntityAssetType, str]] = []

        for mf in manifest.get("mutual_funds", []):
            slug = str(mf["entity_slug"]).strip()
            title = str(mf["title"]).strip()
            self._entity_meta[slug] = ("MUTUAL_FUND", title)
            phrases = [
                slug,
                slug.replace("-", " "),
                title,
                title.split("(")[0].strip(),
                title.split(" - ")[0].strip(),
                str(mf.get("amfi_scheme_code", "")).strip(),
                *[str(a) for a in mf.get("aliases", [])],
            ]
            for phr in phrases:
                p = phr.strip().lower()
                if len(p) >= 3:
                    raw_phrases.append((p, "MUTUAL_FUND", slug))
                    norm = _normalize_phrase(p)
                    words = norm.split()
                    if len(words) >= 2 and len(norm) >= 8:
                        self._fuzzy_phrases.append((norm, words, "MUTUAL_FUND", slug))

        for stk in manifest.get("stocks", []):
            slug = str(stk["entity_slug"]).strip()
            title = str(stk["title"]).strip()
            self._entity_meta[slug] = ("STOCK", title)
            phrases = [
                slug,
                slug.replace("-", " "),
                title,
                title.split("(")[0].strip(),
                str(stk.get("ticker_nse", "")).strip(),
                str(stk.get("bse_code", "")).strip(),
                str(stk.get("isin", "")).strip(),
                *[str(a) for a in stk.get("aliases", [])],
            ]
            for phr in phrases:
                p = phr.strip().lower()
                if len(p) >= 2:
                    raw_phrases.append((p, "STOCK", slug))
                    norm = _normalize_phrase(p)
                    words = norm.split()
                    if (len(words) >= 2 and len(norm) >= 7) or (len(words) == 1 and len(norm) >= 6):
                        self._fuzzy_phrases.append((norm, words, "STOCK", slug))

        self._exact_patterns: list[tuple[re.Pattern[str], EntityAssetType, str]] = []
        seen_phrases: set[str] = set()
        for phrase, asset_type, slug in sorted(raw_phrases, key=lambda item: len(item[0]), reverse=True):
            if phrase in seen_phrases:
                continue
            seen_phrases.add(phrase)
            pattern = re.compile(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", re.IGNORECASE)
            self._exact_patterns.append((pattern, asset_type, slug))

    def get_entity_title(self, slug: str) -> str | None:
        info = self._entity_meta.get(slug)
        return info[1] if info else None

    def get_entity_asset_type(self, slug: str) -> EntityAssetType | None:
        info = self._entity_meta.get(slug)
        return info[0] if info else None

    def lookup(self, query: str) -> list[DetectedEntity]:
        """
        Resolves all mentioned Mutual Funds and Stocks in mention order:
          1. Longest-span non-overlapping exact alias/ticker/ISIN/title lookup.
          2. Contextual AMC shorthand resolution (e.g., "HDFC Mid-cap or Small-cap" -> resolves both).
          3. Bounded fuzzy n-gram matching (`SequenceMatcher >= 0.87`) if no exact entity matched.
        """
        if not query.strip():
            return []

        q_low = query.lower()
        occupied_spans: list[tuple[int, int]] = []
        positioned_hits: list[tuple[int, DetectedEntity]] = []
        seen_slugs: set[str] = set()

        for pattern, asset_type, slug in self._exact_patterns:
            for match in pattern.finditer(q_low):
                m_start, m_end = match.span()
                if any(not (m_end <= s or m_start >= e) for s, e in occupied_spans):
                    continue
                occupied_spans.append((m_start, m_end))
                if slug not in seen_slugs:
                    seen_slugs.add(slug)
                    positioned_hits.append(
                        (
                            m_start,
                            DetectedEntity(
                                asset_type=asset_type,
                                slug=slug,
                                title=self.get_entity_title(slug),
                                match_method="exact",
                            ),
                        )
                    )

        positioned_hits.sort(key=lambda pair: pair[0])
        detected = [item[1] for item in positioned_hits]

        # 2. Contextual AMC inheritance for comparative/compound phrases (e.g., "HDFC Mid-cap or Small-cap")
        for amc_prefix, category_map in _AMC_SHORT_PREFIXES.items():
            if any(ent.slug.startswith(f"{amc_prefix}-") and ent.asset_type == "MUTUAL_FUND" for ent in detected):
                for cat_phrase, target_slug in category_map.items():
                    if target_slug in seen_slugs:
                        continue
                    cat_pat = re.compile(rf"(?<![a-z0-9]){re.escape(cat_phrase)}(?![a-z0-9])", re.IGNORECASE)
                    if cat_pat.search(q_low):
                        seen_slugs.add(target_slug)
                        detected.append(
                            DetectedEntity(
                                asset_type="MUTUAL_FUND",
                                slug=target_slug,
                                title=self.get_entity_title(target_slug),
                                match_method="contextual",
                            )
                        )

        if detected:
            return detected

        # 3. Fuzzy n-gram lookup for minor spelling variations (0 tokens)
        norm_q = _normalize_phrase(query)
        q_words = norm_q.split()
        if not q_words:
            return []

        best_fuzzy: tuple[float, EntityAssetType, str] | None = None
        for cand_norm, cand_words, asset_type, slug in self._fuzzy_phrases:
            k = len(cand_words)
            if len(q_words) < k:
                continue
            first_char = cand_words[0][0]
            for idx in range(len(q_words) - k + 1):
                if q_words[idx][0] != first_char:
                    continue
                window = " ".join(q_words[idx : idx + k])
                ratio = SequenceMatcher(None, window, cand_norm).ratio()
                if ratio >= 0.87 and (best_fuzzy is None or ratio > best_fuzzy[0]):
                    best_fuzzy = (ratio, asset_type, slug)

        if best_fuzzy is not None:
            _, f_asset, f_slug = best_fuzzy
            return [
                DetectedEntity(
                    asset_type=f_asset,
                    slug=f_slug,
                    title=self.get_entity_title(f_slug),
                    match_method="fuzzy",
                )
            ]

        return []


def infer_fact_category(query: str, *, asset_type: str | None = None) -> str | None:
    """Deterministically maps an investor query to its canonical fact_category."""
    q = query.lower()
    if "exit load" in q or "exit-load" in q or "redemption penalty" in q or "graded exit" in q:
        return "exit_load"
    if (
        "expense ratio" in q
        or re.search(r"\bter\b", q)
        or "dp charge" in q
        or "brokerage" in q
        or "zero-commission" in q
        or "zero commission" in q
    ):
        return "expense_ratio"
    if "minimum sip" in q or "min sip" in q or "lock-in" in q or "lock in" in q or "lumpsum" in q:
        return "min_sip"
    if "benchmark" in q or "riskometer" in q:
        return "benchmark_riskometer"
    if (
        re.search(r"\bisin\b", q)
        or "sector" in q
        or "bse code" in q
        or "nse symbol" in q
        or "nse ticker" in q
        or "market cap" in q
        or "exchange symbol" in q
    ):
        return "company_profile"
    if "video kyc" in q or "account activation" in q or "account opening" in q or "onboarding" in q:
        return "onboarding"
    if "kyc" in q or "ckyc" in q or "kra" in q or "digilocker" in q:
        return "kyc"
    if "autopay" in q or "upi mandate" in q or "order in progress" in q or "sip failed" in q or "sip installment" in q:
        return "payments"
    if "capital gains" in q or "tax statement" in q or "tax proof" in q or re.search(r"\bcas\b", q):
        return "statements"
    if "stamp duty" in q or "0.005%" in q or "taxation" in q or "ltcg" in q or "stcg" in q:
        return "taxation"
    if "cut-off" in q or "cutoff" in q or "afternoon deadline" in q:
        return "exit_load"
    if "redemption" in q or "withdraw" in q or "t+1" in q or "t+2" in q or "payout" in q or "settlement" in q:
        return "redemption"
    if "ipo" in q or "asba" in q:
        return "troubleshooting"
    if asset_type == "STOCK":
        return "company_profile"
    if asset_type == "MUTUAL_FUND":
        return "general_facts"
    return None


class OrchestratorAgent:
    """
    Response Loop Agent 1 — Tiered Triage & Query Canonicalizer (`orchestrator.py`):
      - Stage 0 (Deterministic, 0 tokens): Fuzzy entity dictionary across 30 MFs + 30 Stocks;
        fast hard-policy pre-filter for investment advice, performance comparisons, return math,
        and unambiguous non-financial out-of-scope queries.
      - Stage 1 (Lightweight Classifier): Constrained JSON output (`OrchestratorDecision`) via
        `ModelRouter` (`orchestrator` profile) with deterministic zero-downtime fallback when
        cloud/local LLM endpoints are offline.
      - Side Effect: Persists `(question_id, canonical_topic_key, created_at)` into
        `question_topic_events` to drive the `>= 5x/week` cross-loop escalation trigger.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model_router: ModelRouter | None = None,
        pii_firewall: PIIFirewall | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        event_bus: Any = None,
        corpus_manifest: dict[str, Any] | None = None,
        enable_stage1_llm: bool = True,
    ) -> None:
        self._settings = settings or get_settings()
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._model_router = model_router
        self._session_factory = session_factory
        self._event_bus = event_bus
        self._manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._dictionary = FuzzyEntityDictionary(self._manifest)
        self._enable_stage1_llm = enable_stage1_llm

    @property
    def entity_dictionary(self) -> FuzzyEntityDictionary:
        return self._dictionary

    async def classify(
        self,
        sanitized_text: str,
        *,
        question_id: uuid.UUID | None = None,
        received_at: datetime | None = None,
        session: AsyncSession | None = None,
        topic_store: Any = None,
        log_topic_event: bool = True,
    ) -> OrchestratorDecision:
        start = time.perf_counter()

        # Verify input is clean of raw PII before classification
        scan = self._firewall.scan(sanitized_text)
        if scan.contains_pii:
            raise PIILeakageException(
                boundary="orchestrator_input",
                field_name="sanitized_text",
                categories=scan.detected_categories,
            )

        clean_query = sanitized_text.strip()
        entities = self._dictionary.lookup(clean_query)

        # ----------------------------------------------------------------------
        # Stage 0: Deterministic Pre-Filter (0 tokens, < 5ms)
        # ----------------------------------------------------------------------
        stage0_decision = self._run_stage0_prefilter(clean_query, entities)
        if stage0_decision is not None:
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            stage0_decision.telemetry = {
                "stage": "STAGE_0_DETERMINISTIC",
                "latency_ms": elapsed_ms,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cache_hit": False,
            }
            if log_topic_event and question_id is not None:
                count_7d = await self.record_topic_event(
                    question_id=question_id,
                    decision=stage0_decision,
                    created_at=received_at,
                    session=session,
                    topic_store=topic_store,
                )
                stage0_decision.topic_question_count_7d = count_7d
            return stage0_decision

        # ----------------------------------------------------------------------
        # Stage 1: Lightweight Constrained JSON Classifier (with offline fallback)
        # ----------------------------------------------------------------------
        decision = await self._run_stage1_classifier(clean_query, entities, start_time=start)

        if log_topic_event and question_id is not None:
            count_7d = await self.record_topic_event(
                question_id=question_id,
                decision=decision,
                created_at=received_at,
                session=session,
                topic_store=topic_store,
            )
            decision.topic_question_count_7d = count_7d

        return decision

    def _run_stage0_prefilter(
        self,
        query: str,
        entities: list[DetectedEntity],
    ) -> OrchestratorDecision | None:
        """
        Catches obvious return-calculation, fund-comparison, investment-advice, and
        unrelated non-financial queries deterministically at 0 token cost.
        """
        # 1. Return calculation / CAGR / SIP projection requests
        if any(pat.search(query) for pat in _RETURN_CALC_PATTERNS):
            topic_key, topic_label = self._build_canonical_topic(
                intent="RETURN_CALCULATION",
                entities=entities,
                fact_category="return_calc_refusal",
            )
            return OrchestratorDecision(
                intent="RETURN_CALCULATION",
                retrieval_strategy="NONE",
                detected_entities=entities,
                fact_category="return_calc_refusal",
                canonical_topic_key=topic_key,
                canonical_topic_label=topic_label,
                routing_queue="COMPLIANCE_REFUSAL",
                internal_routing_note=(
                    "Routed to Compliance Refusal (Stage 0); return calculation / CAGR projection blocked per SEBI/AMFI facts-only policy."
                ),
                requires_rag=False,
                classification_stage="STAGE_0_DETERMINISTIC",
            )

        # 2. Performance / fund / stock comparison requests
        if any(pat.search(query) for pat in _COMPARISON_PATTERNS):
            topic_key, topic_label = self._build_canonical_topic(
                intent="PERFORMANCE_COMPARISON",
                entities=entities,
                fact_category="comparison_refusal",
            )
            return OrchestratorDecision(
                intent="PERFORMANCE_COMPARISON",
                retrieval_strategy="NONE",
                detected_entities=entities,
                fact_category="comparison_refusal",
                canonical_topic_key=topic_key,
                canonical_topic_label=topic_label,
                routing_queue="COMPLIANCE_REFUSAL",
                internal_routing_note=(
                    "Routed to Compliance Refusal (Stage 0); comparative performance/selection query blocked per facts-only policy."
                ),
                requires_rag=False,
                classification_stage="STAGE_0_DETERMINISTIC",
            )

        # 3. Prescriptive buy / sell / invest / recommend advice requests
        if any(pat.search(query) for pat in _ADVICE_PATTERNS):
            topic_key, topic_label = self._build_canonical_topic(
                intent="ADVICE_REQUEST",
                entities=entities,
                fact_category="advice_refusal",
            )
            return OrchestratorDecision(
                intent="ADVICE_REQUEST",
                retrieval_strategy="NONE",
                detected_entities=entities,
                fact_category="advice_refusal",
                canonical_topic_key=topic_key,
                canonical_topic_label=topic_label,
                routing_queue="COMPLIANCE_REFUSAL",
                internal_routing_note=(
                    "Routed to Compliance Refusal (Stage 0); personalized investment recommendation blocked per SEBI/AMFI rules."
                ),
                requires_rag=False,
                classification_stage="STAGE_0_DETERMINISTIC",
            )

        # 4. Obvious non-financial / unsupported domain queries when zero tracked entity matched
        if not entities and _OBVIOUS_NON_FINANCIAL_OOS_PATTERN.search(query):
            return OrchestratorDecision(
                intent="OUT_OF_SCOPE",
                retrieval_strategy="NONE",
                detected_entities=[],
                fact_category="out_of_scope",
                canonical_topic_key="out_of_scope::unsupported_domain",
                canonical_topic_label="Out of Scope - Unsupported Domain",
                routing_queue="GENERAL_SUPPORT",
                internal_routing_note=(
                    "Stage 0 out-of-scope pre-filter matched unsupported non-Groww topic; returning 4-category capability fallback."
                ),
                requires_rag=False,
                classification_stage="STAGE_0_DETERMINISTIC",
            )

        return None

    async def _run_stage1_classifier(
        self,
        query: str,
        entities: list[DetectedEntity],
        *,
        start_time: float,
    ) -> OrchestratorDecision:
        primary_entity = entities[0] if entities else None
        inferred_fact_cat = infer_fact_category(
            query,
            asset_type=primary_entity.asset_type if primary_entity else None,
        )

        if self._enable_stage1_llm and self._model_router is not None:
            try:
                entity_hint = (
                    ", ".join(f"{e.asset_type}:{e.slug}" for e in entities)
                    if entities
                    else "none"
                )
                user_msg = (
                    f"Investor question: {query}\n"
                    f"Pre-detected official entities: {entity_hint}"
                )
                llm_out, tel = await self._model_router.complete_structured(
                    "orchestrator",
                    [{"role": "user", "content": user_msg}],
                    _Stage1LLMClassification,
                    system_prompt=_ORCHESTRATOR_SYSTEM_PROMPT,
                )
                decision = self._normalize_decision(
                    query=query,
                    intent=llm_out.intent,
                    raw_strategy=llm_out.retrieval_strategy,
                    entities=entities,
                    fact_category=inferred_fact_cat or llm_out.fact_category,
                    stage="STAGE_1_LLM",
                    llm_note=llm_out.internal_routing_note,
                )
                decision.telemetry = {
                    "stage": "STAGE_1_LLM",
                    "model": tel.model,
                    "latency_ms": round((time.perf_counter() - start_time) * 1000.0, 2),
                    "prompt_tokens": tel.prompt_tokens,
                    "completion_tokens": tel.completion_tokens,
                    "cache_hit": tel.cache_hit,
                }
                return decision
            except PIILeakageException:
                raise
            except (ModelRouterError, httpx.HTTPError, ValueError, KeyError, OSError) as exc:
                logger.info(
                    "Stage 1 LLM classifier unavailable (%s); using deterministic Stage 1 classifier.",
                    exc.__class__.__name__,
                )

        # Deterministic Stage 1 classification fallback
        det_intent, det_strategy = self._classify_deterministic_rules(query, entities)
        decision = self._normalize_decision(
            query=query,
            intent=det_intent,
            raw_strategy=det_strategy,
            entities=entities,
            fact_category=inferred_fact_cat,
            stage="STAGE_1_FALLBACK",
            llm_note=None,
        )
        decision.telemetry = {
            "stage": "STAGE_1_FALLBACK",
            "latency_ms": round((time.perf_counter() - start_time) * 1000.0, 2),
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_hit": False,
        }
        return decision

    def _classify_deterministic_rules(
        self,
        query: str,
        entities: list[DetectedEntity],
    ) -> tuple[IntentClass, OrchestratorRetrievalStrategy]:
        q_lower = query.lower()
        has_live = bool(_LIVE_PRICE_SIGNAL_RE.search(query))
        has_static = bool(_STATIC_FACT_SIGNAL_RE.search(query))
        has_app = bool(_APP_CONFUSION_SIGNAL_RE.search(query))
        has_reg = bool(_REGULATORY_SIGNAL_RE.search(query))
        primary = entities[0] if entities else None

        if primary is not None:
            if has_live and has_static:
                return "LIVE_PRICE", "HYBRID"
            if has_live:
                return "LIVE_PRICE", "LIVE_SCRAPE"
            if primary.asset_type == "MUTUAL_FUND":
                return "FUND_FACT", "STATIC_RAG"
            if primary.asset_type == "STOCK":
                return "STOCK_FACT", "STATIC_RAG"

        if "delivery shares" in q_lower and ("cdsl" in q_lower or "nsdl" in q_lower or "credit" in q_lower):
            return "STOCK_FACT", "STATIC_RAG"

        if ("stamp duty" in q_lower or "afternoon deadline" in q_lower or "expense ratio" in q_lower) and not has_app:
            return "FUND_FACT", "STATIC_RAG"

        if has_app or ("redemption" in q_lower and ("money" in q_lower or "bank account" in q_lower)):
            return "APP_CONFUSION", "STATIC_RAG"

        if has_reg:
            return "APP_CONFUSION", "STATIC_RAG"

        if has_static or "mutual fund" in q_lower or "sip" in q_lower or "stock" in q_lower:
            # Route financial queries without a recognized entity through RAG so attempted_docs are searched truthfully
            return "FUND_FACT", "STATIC_RAG"

        return "OUT_OF_SCOPE", "STATIC_RAG"

    def _normalize_decision(
        self,
        *,
        query: str,
        intent: IntentClass,
        raw_strategy: OrchestratorRetrievalStrategy,
        entities: list[DetectedEntity],
        fact_category: str | None,
        stage: Literal["STAGE_0_DETERMINISTIC", "STAGE_1_LLM", "STAGE_1_FALLBACK"],
        llm_note: str | None,
    ) -> OrchestratorDecision:
        primary = entities[0] if entities else None
        has_live = bool(_LIVE_PRICE_SIGNAL_RE.search(query))
        has_static = bool(_STATIC_FACT_SIGNAL_RE.search(query))

        # Enforce hard refusal invariants even if Stage 1 LLM classified a refusal intent
        if intent in ("ADVICE_REQUEST", "PERFORMANCE_COMPARISON", "RETURN_CALCULATION"):
            refusal_cat = {
                "ADVICE_REQUEST": "advice_refusal",
                "PERFORMANCE_COMPARISON": "comparison_refusal",
                "RETURN_CALCULATION": "return_calc_refusal",
            }[intent]
            t_key, t_label = self._build_canonical_topic(
                intent=intent,
                entities=entities,
                fact_category=refusal_cat,
            )
            return OrchestratorDecision(
                intent=intent,
                retrieval_strategy="NONE",
                detected_entities=entities,
                fact_category=refusal_cat,
                canonical_topic_key=t_key,
                canonical_topic_label=t_label,
                routing_queue="COMPLIANCE_REFUSAL",
                internal_routing_note=llm_note
                or f"Routed to Compliance Refusal ({intent}); facts-only SEBI/AMFI boundary enforced.",
                requires_rag=False,
                classification_stage=stage,
            )

        # Calibrate live vs static vs hybrid retrieval strategy deterministically
        strategy: OrchestratorRetrievalStrategy = raw_strategy
        if primary is not None and has_live:
            strategy = "HYBRID" if has_static else "LIVE_SCRAPE"
            intent = "LIVE_PRICE"
        elif strategy in ("LIVE_SCRAPE", "HYBRID") and primary is None:
            strategy = "STATIC_RAG"

        if intent == "OUT_OF_SCOPE":
            # Run bounded corpus search unless Stage 0 already ruled out non-financial domain
            t_key, t_label = "out_of_scope::untracked_topic", "Out of Scope / Uncovered Query"
            return OrchestratorDecision(
                intent="OUT_OF_SCOPE",
                retrieval_strategy="STATIC_RAG" if strategy != "NONE" else "NONE",
                detected_entities=entities,
                fact_category="out_of_scope",
                canonical_topic_key=t_key,
                canonical_topic_label=t_label,
                routing_queue="GENERAL_SUPPORT",
                internal_routing_note=llm_note
                or "Query outside tracked 30-MF / 30-Stock / Groww official corpus; routed for capability fallback.",
                requires_rag=(strategy != "NONE"),
                classification_stage=stage,
            )

        effective_cat = fact_category
        if strategy == "LIVE_SCRAPE":
            effective_cat = "live_nav" if (primary and primary.asset_type == "MUTUAL_FUND") else "live_price"
        elif strategy == "HYBRID" and not effective_cat:
            effective_cat = "live_and_facts"
        elif not effective_cat:
            effective_cat = "general_facts"

        t_key, t_label = self._build_canonical_topic(
            intent=intent,
            entities=entities,
            fact_category=effective_cat,
        )
        queue = self._resolve_routing_queue(
            intent=intent,
            primary_entity=primary,
            fact_category=effective_cat,
        )
        note = llm_note or (
            f"Routed to {queue} via {strategy}; topic canonicalized to '{t_key}'."
        )
        return OrchestratorDecision(
            intent=intent,
            retrieval_strategy=strategy,
            detected_entities=entities,
            fact_category=effective_cat,
            canonical_topic_key=t_key,
            canonical_topic_label=t_label,
            routing_queue=queue,
            internal_routing_note=note,
            requires_rag=True,
            classification_stage=stage,
        )

    @staticmethod
    def _build_canonical_topic(
        *,
        intent: IntentClass,
        entities: list[DetectedEntity],
        fact_category: str | None,
    ) -> tuple[str, str]:
        cat_key = (fact_category or "general_facts").strip().lower()
        cat_label = _FACT_CATEGORY_LABELS.get(cat_key, cat_key.replace("_", " ").title())

        if entities:
            primary = entities[0]
            short_title = (primary.title or primary.slug).split(" - ")[0].strip()
            return f"{primary.slug}::{cat_key}", f"{short_title} - {cat_label}"

        if intent == "APP_CONFUSION":
            return f"platform::{cat_key}", f"Groww Platform - {cat_label}"
        if intent in ("ADVICE_REQUEST", "PERFORMANCE_COMPARISON", "RETURN_CALCULATION"):
            return f"compliance::{cat_key}", f"Compliance Boundary - {cat_label}"
        return f"general::{cat_key}", f"General Support - {cat_label}"

    @staticmethod
    def _resolve_routing_queue(
        *,
        intent: IntentClass,
        primary_entity: DetectedEntity | None,
        fact_category: str | None,
    ) -> RoutingQueue:
        if intent in ("ADVICE_REQUEST", "PERFORMANCE_COMPARISON", "RETURN_CALCULATION"):
            return "COMPLIANCE_REFUSAL"
        if fact_category in ("kyc", "onboarding"):
            return "KYC_SUPPORT"
        if fact_category in ("payments", "redemption"):
            return "PAYMENTS_OPS"
        if primary_entity and primary_entity.asset_type == "STOCK":
            return "EQUITY_OPS"
        if intent == "STOCK_FACT":
            return "EQUITY_OPS"
        if primary_entity and primary_entity.asset_type == "MUTUAL_FUND":
            return "MUTUAL_FUND_OPS"
        if intent == "FUND_FACT":
            return "MUTUAL_FUND_OPS"
        return "GENERAL_SUPPORT"

    # --------------------------------------------------------------------------
    # Cross-Loop Topic Frequency Tracker (`question_topic_events`)
    # --------------------------------------------------------------------------
    async def record_topic_event(
        self,
        *,
        question_id: uuid.UUID,
        decision: OrchestratorDecision,
        created_at: datetime | None = None,
        session: AsyncSession | None = None,
        topic_store: Any = None,
    ) -> int:
        """
        Logs `(question_id, canonical_topic_key, created_at)` into `question_topic_events`
        and returns the rolling 7-day distinct question count for that canonical topic.
        Emits `TopicSpikeEvent` on `event_bus` when crossing the `>= 5x/week` threshold
        (or emerging `3x` warning).
        """
        timestamp = (created_at or datetime.now(UTC)).astimezone(UTC)
        topic_vec = compute_deterministic_embedding(
            f"{decision.canonical_topic_key} {decision.canonical_topic_label}"
        )

        # Optional injected store for offline unit/API tests
        if topic_store is not None and hasattr(topic_store, "record_topic_event"):
            count_7d, sample_ids = await topic_store.record_topic_event(
                question_id=question_id,
                canonical_topic_key=decision.canonical_topic_key,
                canonical_topic_label=decision.canonical_topic_label,
                topic_embedding=topic_vec,
                created_at=timestamp,
            )
            await self._maybe_emit_spike_event(
                decision=decision,
                count_7d=count_7d,
                sample_ids=sample_ids,
            )
            return count_7d

        active_session, owns_session = self._acquire_session(session)
        if active_session is None:
            return 1

        try:
            event_row = QuestionTopicEvent(
                id=uuid.uuid4(),
                question_id=question_id,
                canonical_topic_key=decision.canonical_topic_key,
                canonical_topic_label=decision.canonical_topic_label,
                topic_embedding=topic_vec,
                created_at=timestamp,
            )
            active_session.add(event_row)
            await active_session.flush()

            window_start = timestamp - timedelta(days=7)
            count_stmt = select(func.count(func.distinct(QuestionTopicEvent.question_id))).where(
                QuestionTopicEvent.canonical_topic_key == decision.canonical_topic_key,
                QuestionTopicEvent.created_at >= window_start,
            )
            count_7d = int((await active_session.execute(count_stmt)).scalar_one() or 1)

            sample_stmt = (
                select(QuestionTopicEvent.question_id)
                .where(
                    QuestionTopicEvent.canonical_topic_key == decision.canonical_topic_key,
                    QuestionTopicEvent.created_at >= window_start,
                )
                .order_by(QuestionTopicEvent.created_at.desc())
                .limit(10)
            )
            raw_ids = list((await active_session.execute(sample_stmt)).scalars().all())
            dedup_ids: list[uuid.UUID] = []
            for qid in raw_ids:
                if qid not in dedup_ids:
                    dedup_ids.append(qid)

            if owns_session:
                await active_session.commit()

            await self._maybe_emit_spike_event(
                decision=decision,
                count_7d=count_7d,
                sample_ids=dedup_ids,
            )
            return count_7d
        except PIILeakageException:
            raise
        except Exception as exc:
            logger.debug(
                "Topic event DB persistence skipped (%s): %s",
                decision.canonical_topic_key,
                exc.__class__.__name__,
            )
            return 1
        finally:
            if owns_session and active_session is not None:
                await active_session.close()

    async def _maybe_emit_spike_event(
        self,
        *,
        decision: OrchestratorDecision,
        count_7d: int,
        sample_ids: list[uuid.UUID],
    ) -> None:
        if self._event_bus is None:
            return
        if decision.canonical_topic_key.startswith(("out_of_scope::", "compliance::")):
            return

        threshold = int(self._settings.faq_spike_weekly_threshold)
        if count_7d >= threshold:
            await self._event_bus.publish(
                TopicSpikeEvent(
                    source_loop_id="response_loop",
                    canonical_topic_key=decision.canonical_topic_key,
                    canonical_topic_label=decision.canonical_topic_label,
                    question_count_7d=count_7d,
                    sample_question_ids=tuple(sample_ids[:5]),
                    is_emerging_warning=False,
                )
            )
        elif count_7d == max(3, threshold - 2):
            await self._event_bus.publish(
                TopicSpikeEvent(
                    source_loop_id="response_loop",
                    canonical_topic_key=decision.canonical_topic_key,
                    canonical_topic_label=decision.canonical_topic_label,
                    question_count_7d=count_7d,
                    sample_question_ids=tuple(sample_ids[:5]),
                    is_emerging_warning=True,
                )
            )

    def _acquire_session(
        self,
        explicit_session: AsyncSession | None,
    ) -> tuple[AsyncSession | None, bool]:
        if explicit_session is not None:
            return explicit_session, False
        if self._session_factory is not None:
            factory = self._session_factory() if callable(self._session_factory) and not isinstance(self._session_factory, async_sessionmaker) else self._session_factory
            if callable(factory):
                return factory(), True
        return None, False
