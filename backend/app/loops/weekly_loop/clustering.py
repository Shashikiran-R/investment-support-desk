from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
import logging
import re
import time
from typing import Any
import uuid

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings, get_settings
from app.llm.model_router import ModelRouter, ModelRouterError
from app.loops.weekly_loop.ingestion import ScrubbedPlayStoreReview
from app.rag.embeddings import cosine_similarity, embed_texts_resilient
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall

logger = logging.getLogger("isd.loops.weekly.clustering")

CANONICAL_DOMAIN_BUCKETS: tuple[str, ...] = (
    "Onboarding",
    "KYC",
    "Payments",
    "Statements",
    "Withdrawals",
    "Orders/UI",
    "Fees/Charges",
)


@dataclass(frozen=True, slots=True)
class _BucketSpec:
    name: str
    prototype_text: str
    keyword_patterns: tuple[tuple[re.Pattern[str], float], ...]
    affinity_partner: str
    default_confusion_key: str
    default_confusion_title: str
    default_rag_query: str
    sub_issue_labels: tuple[tuple[re.Pattern[str], str], ...]


_BUCKET_SPECS: dict[str, _BucketSpec] = {
    "Onboarding": _BucketSpec(
        name="Onboarding",
        prototype_text=(
            "New account opening onboarding demat activation video verification nominee e-sign "
            "bank verification first-time setup delay on Groww."
        ),
        keyword_patterns=(
            (re.compile(r"\b(?:onboarding|account\s+opening|open\s+account|account\s+activation)\b", re.I), 2.5),
            (re.compile(r"\b(?:video\s+verification|e[\s-]?sign|digilocker|nominee|new\s+demat)\b", re.I), 2.0),
            (re.compile(r"\b(?:first[\s-]?time|sign[\s-]?up|registration|activate\s+demat)\b", re.I), 1.4),
        ),
        affinity_partner="KYC",
        default_confusion_key="general::onboarding",
        default_confusion_title="Demat & Mutual Fund Account Onboarding and Activation Steps",
        default_rag_query="Groww demat and mutual fund account opening onboarding video KYC activation timeline and rules",
        sub_issue_labels=(
            (re.compile(r"e[\s-]?sign|nominee", re.I), "e-sign and nominee verification"),
            (re.compile(r"demat|activation", re.I), "demat account activation delays"),
            (re.compile(r"video", re.I), "video onboarding verification"),
        ),
    ),
    "KYC": _BucketSpec(
        name="KYC",
        prototype_text=(
            "KYC verification stuck Re-KYC CKYC KRA validation address proof pan linkage "
            "signature mismatch blocking mutual fund SIP investment."
        ),
        keyword_patterns=(
            (re.compile(r"\b(?:re[\s-]?kyc|ckyc|kra\b|kyc)\b", re.I), 2.8),
            (re.compile(r"\b(?:address\s+proof|signature\s+mismatch|verification\s+stuck|kra\s+verified)\b", re.I), 2.0),
            (re.compile(r"\b(?:identity\s+verification|cvl|cams\s+kra|ndml)\b", re.I), 1.6),
        ),
        affinity_partner="Onboarding",
        default_confusion_key="general::rekyc_verification",
        default_confusion_title="KYC & Re-KYC Verification Status (KRA / CKYC) and Mutual Fund Access",
        default_rag_query="Groww KYC verification Re-KYC KRA validation CKYC status requirements for mutual funds",
        sub_issue_labels=(
            (re.compile(r"re[\s-]?kyc|kra", re.I), "KRA Re-KYC validation holds"),
            (re.compile(r"ckyc|modification", re.I), "CKYC modification status sync"),
            (re.compile(r"signature|proof", re.I), "document and signature verification"),
        ),
    ),
    "Payments": _BucketSpec(
        name="Payments",
        prototype_text=(
            "UPI autopay mandate NACH debit SIP installment payment pending netbanking money "
            "deducted cut-off NAV allotment IPO mandate block."
        ),
        keyword_patterns=(
            (re.compile(r"\b(?:autopay|upi\s+mandate|nach|otm\b|mandate)\b", re.I), 2.7),
            (re.compile(r"\b(?:payment\s+pending|debited|netbanking|sip\s+installment|upi)\b", re.I), 2.1),
            (re.compile(r"\b(?:bank\s+debit|payment\s+failed|allotment\s+delayed)\b", re.I), 1.6),
        ),
        affinity_partner="Withdrawals",
        default_confusion_key="general::upi_autopay_sip",
        default_confusion_title="UPI Autopay / NACH Mandate Timelines & SIP NAV Cut-Off Rules",
        default_rag_query="Groww UPI mandate autopay SIP payment deduction T+1 T+2 allotment and AMFI NAV cut-off timings",
        sub_issue_labels=(
            (re.compile(r"autopay|mandate|nach", re.I), "UPI Autopay and NACH mandate sync"),
            (re.compile(r"cut[\s-]?off|nav|allotment", re.I), "payment realization and NAV cut-off allotment"),
            (re.compile(r"ipo", re.I), "IPO ASBA UPI mandate release"),
        ),
    ),
    "Statements": _BucketSpec(
        name="Statements",
        prototype_text=(
            "Capital gains tax statement STCG LTCG report CAS consolidated account statement "
            "ELSS Section 80C tax proof PDF download contract note."
        ),
        keyword_patterns=(
            (re.compile(r"\b(?:capital\s+gains?|tax\s+statement|tax\s+proof|\bcas\b|80c)\b", re.I), 2.8),
            (re.compile(r"\b(?:statement|stcg|ltcg|contract\s+note|p&l\s+report|pdf\s+download)\b", re.I), 2.1),
            (re.compile(r"\b(?:reports?\s+and\s+statements?|fy\s+filing|consolidated)\b", re.I), 1.6),
        ),
        affinity_partner="Fees/Charges",
        default_confusion_key="general::capital_gains_cas",
        default_confusion_title="Capital Gains Statements, Consolidated Account Statement (CAS) & ELSS 80C Proofs",
        default_rag_query="Groww capital gains tax statement STCG LTCG CAS download and ELSS Section 80C tax proof",
        sub_issue_labels=(
            (re.compile(r"capital\s+gains?|stcg|ltcg", re.I), "STCG/LTCG capital gains report formatting"),
            (re.compile(r"80c|elss|tax\s+proof", re.I), "ELSS Section 80C investment proof downloads"),
            (re.compile(r"\bcas\b|consolidated", re.I), "CAS portfolio statement export"),
        ),
    ),
    "Withdrawals": _BucketSpec(
        name="Withdrawals",
        prototype_text=(
            "Mutual fund redemption payout T+1 T+2 settlement bank credit delayed Groww balance "
            "wallet withdrawal NEFT UTR tracking."
        ),
        keyword_patterns=(
            (re.compile(r"\b(?:withdrawal|withdraw|payout|bank\s+credit|utr\b)\b", re.I), 2.6),
            (re.compile(r"\b(?:t\+1|t\+2|t\+3|redemption\s+placed|settlement)\b", re.I), 2.2),
            (re.compile(r"\b(?:wallet\s+balance|groww\s+balance|neft|imps)\b", re.I), 1.7),
        ),
        affinity_partner="Payments",
        default_confusion_key="general::redemption_settlement",
        default_confusion_title="Mutual Fund Redemption Settlement Cycles (T+1 / T+2) & Wallet Withdrawals",
        default_rag_query="Groww mutual fund redemption settlement T+1 T+2 bank payout and wallet withdrawal timelines",
        sub_issue_labels=(
            (re.compile(r"t\+1|t\+2|redemption", re.I), "T+1/T+2 mutual fund redemption payout tracking"),
            (re.compile(r"wallet|balance", re.I), "wallet balance withdrawal settlement"),
            (re.compile(r"utr|neft", re.I), "NEFT/IMPS UTR credit visibility"),
        ),
    ),
    "Orders/UI": _BucketSpec(
        name="Orders/UI",
        prototype_text=(
            "Stock order execution NSE BSE limit order market open app freeze UI lag chart "
            "watchlist dashboard crash navigation."
        ),
        keyword_patterns=(
            (re.compile(r"\b(?:order\s+book|limit\s+order|market\s+open|watchlist|chart)\b", re.I), 2.6),
            (re.compile(r"\b(?:\bui\b|dashboard|froze|freeze|crash|lag|lags|screen)\b", re.I), 1.9),
            (re.compile(r"\b(?:intraday|gtt|stop\s+loss|order\s+execution)\b", re.I), 2.0),
        ),
        affinity_partner="Payments",
        default_confusion_key="general::equity_execution_t1",
        default_confusion_title="Equity Order Execution, T+1 Rolling Settlement & Market Hours Rules",
        default_rag_query="Groww equity stock order execution NSE BSE T+1 delivery settlement and IPO order rules",
        sub_issue_labels=(
            (re.compile(r"order|market\s+open|limit", re.I), "market-open order modification responsiveness"),
            (re.compile(r"chart|watchlist|dashboard|\bui\b", re.I), "watchlist and chart refresh latency"),
        ),
    ),
    "Fees/Charges": _BucketSpec(
        name="Fees/Charges",
        prototype_text=(
            "Exit load 1% deduction within 1 year 365 days total expense ratio TER stamp duty "
            "0.005% DP charges CDSL depository brokerage fee."
        ),
        keyword_patterns=(
            (re.compile(r"\b(?:exit\s+load|expense\s+ratio|\bter\b|stamp\s+duty|dp\s+charges?)\b", re.I), 3.0),
            (re.compile(r"\b(?:brokerage|depository\s+fee|charges?|commission|fee\s+breakdown|fifo)\b", re.I), 2.0),
            (re.compile(r"\b(?:0\.005%|365\s+days|1%\s+exit|free[\s-]?unit)\b", re.I), 2.2),
        ),
        affinity_partner="Statements",
        default_confusion_key="general::exit_load_ter_stamp_duty",
        default_confusion_title="Mutual Fund Exit Load Window, Total Expense Ratio (TER) & Stamp Duty Rules",
        default_rag_query="Mutual fund exit load 1 year 365 days FIFO redemption Total Expense Ratio TER 0.005% stamp duty and Groww DP charges",
        sub_issue_labels=(
            (re.compile(r"exit\s+load|365|fifo|free[\s-]?unit", re.I), "1-year FIFO exit-load window visibility"),
            (re.compile(r"expense\s+ratio|\bter\b|stamp\s+duty", re.I), "TER and 0.005% stamp duty disclosure"),
            (re.compile(r"dp\s+charges?|brokerage|cdsl", re.I), "CDSL DP and equity sell charges breakdown"),
        ),
    ),
}


class _LLMThemeSummariesOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    theme_summaries: dict[str, str] = Field(default_factory=dict)
    top_confusion_title: str | None = None
    top_confusion_query: str | None = None


@dataclass(slots=True)
class RecurringConfusionSignal:
    """Identifies the top recurring product/fee confusion extracted from top themes for Explainer synthesis."""

    topic_key: str
    topic_title: str
    rag_query: str
    source_theme_name: str
    supporting_review_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic_key": self.topic_key,
            "topic_title": self.topic_title,
            "rag_query": self.rag_query,
            "source_theme_name": self.source_theme_name,
            "supporting_review_count": self.supporting_review_count,
        }


@dataclass(slots=True)
class ClusteredTheme:
    """Single theme cluster (`rank_order` 1..5) with 100% traced Play Store review IDs."""

    theme_id: uuid.UUID
    theme_name: str
    domain_buckets: list[str]
    review_count: int
    pct_of_total: Decimal
    avg_rating: Decimal
    rank_order: int
    is_top_three: bool
    summary: str
    reviews: list[ScrubbedPlayStoreReview] = field(default_factory=list)

    @property
    def review_ids(self) -> list[uuid.UUID]:
        return [r.id for r in self.reviews]

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme_id": str(self.theme_id),
            "theme_name": self.theme_name,
            "domain_buckets": list(self.domain_buckets),
            "review_count": self.review_count,
            "pct_of_total": float(self.pct_of_total),
            "avg_rating": float(self.avg_rating),
            "rank_order": self.rank_order,
            "is_top_three": self.is_top_three,
            "summary": self.summary,
            "linked_review_ids": [str(r.id) for r in self.reviews],
        }


@dataclass(slots=True)
class ClusteringResult:
    """Complete output of `ThemeClusteringEngine` strictly bounded to `<= max_themes`."""

    themes: list[ClusteredTheme]
    total_reviews: int
    top_confusion: RecurringConfusionSignal
    telemetry: dict[str, Any] = field(default_factory=dict)

    @property
    def top_three_themes(self) -> list[ClusteredTheme]:
        return [t for t in self.themes if t.is_top_three]


def _mean_vector(vectors: list[list[float]]) -> list[float]:
    if not vectors:
        return []
    dim = len(vectors[0])
    acc = [0.0] * dim
    for vec in vectors:
        for idx, val in enumerate(vec):
            acc[idx] += val
    n = float(len(vectors))
    return [v / n for v in acc]


def _quantize_2dp(value: float) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class ThemeClusteringEngine:
    """
    Constrained Theme Clustering Engine (`backend/app/loops/weekly_loop/clustering.py`):
      1. Embeds scrubbed Play Store reviews via `embed_texts_resilient`.
      2. Assigns every review to canonical domain buckets (`Onboarding`, `KYC`, `Payments`,
         `Statements`, `Withdrawals`, `Orders/UI`, `Fees/Charges`) via hybrid lexical + vector scoring.
      3. Agglomeratively merges clusters strictly down to `max_themes <= 5` (preserving 100% of review links).
      4. Ranks descending by `review_count` (tie-breaker: lower `avg_rating`), flags Top 3 (`is_top_three = True`),
         and extracts the top recurring product/fee confusion for Canonical Explainer synthesis.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model_router: ModelRouter | None = None,
        pii_firewall: PIIFirewall | None = None,
        enable_llm_refinement: bool = True,
    ) -> None:
        self._settings = settings or get_settings()
        self._model_router = model_router
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._enable_llm_refinement = enable_llm_refinement

    async def cluster_reviews(
        self,
        reviews: list[ScrubbedPlayStoreReview],
        *,
        max_themes: int | None = None,
        top_themes_count: int | None = None,
    ) -> ClusteringResult:
        start = time.perf_counter()
        if not reviews:
            raise ValueError("Cannot cluster an empty Play Store review set.")

        effective_max_themes = min(5, max(1, int(max_themes or self._settings.max_weekly_themes)))
        effective_top_k = min(3, effective_max_themes, max(1, int(top_themes_count or self._settings.top_weekly_themes)))

        # Verify every input review is already PII-scrubbed before embedding
        for idx, rev in enumerate(reviews):
            scan = self._firewall.scan(rev.text_scrubbed)
            if scan.contains_pii:
                raise PIILeakageException(
                    boundary="weekly_theme_clustering_input",
                    field_name=f"reviews[{idx}].text_scrubbed",
                    categories=scan.detected_categories,
                )

        bucket_names = list(CANONICAL_DOMAIN_BUCKETS)
        prototype_texts = [_BUCKET_SPECS[b].prototype_text for b in bucket_names]
        review_texts = [r.text_scrubbed for r in reviews]

        emb_batch = await embed_texts_resilient(
            [*prototype_texts, *review_texts],
            model_router=self._model_router,
            pii_firewall=self._firewall,
        )
        proto_vecs = {
            b_name: emb_batch.embeddings[i]
            for i, b_name in enumerate(bucket_names)
        }
        rev_vecs = emb_batch.embeddings[len(bucket_names) :]

        # Step 1: Assign every review to its highest-scoring canonical domain bucket
        grouped_reviews: dict[str, list[tuple[ScrubbedPlayStoreReview, list[float]]]] = {
            b: [] for b in bucket_names
        }
        for rev, r_vec in zip(reviews, rev_vecs, strict=True):
            best_bucket = self._assign_single_review(rev.text_scrubbed, r_vec, proto_vecs)
            grouped_reviews[best_bucket].append((rev, r_vec))

        # Build active cluster records for non-empty buckets
        active_clusters: list[dict[str, Any]] = []
        for b_name in bucket_names:
            items = grouped_reviews[b_name]
            if not items:
                continue
            active_clusters.append(
                {
                    "primary_bucket": b_name,
                    "buckets": [b_name],
                    "items": list(items),
                    "centroid": _mean_vector([vec for _, vec in items]),
                }
            )

        # Step 2: Constrained agglomerative merge strictly to `<= effective_max_themes` (<= 5)
        while len(active_clusters) > effective_max_themes:
            # Select smallest cluster to merge (tie-break: higher avg_rating merges first so severe issues stay distinct)
            active_clusters.sort(
                key=lambda c: (
                    len(c["items"]),
                    sum(r.rating for r, _ in c["items"]) / len(c["items"]),
                    c["primary_bucket"],
                )
            )
            source_cluster = active_clusters.pop(0)
            src_spec = _BUCKET_SPECS[source_cluster["primary_bucket"]]

            best_target_idx = 0
            best_merge_score = -2.0
            for idx, candidate in enumerate(active_clusters):
                cos = cosine_similarity(source_cluster["centroid"], candidate["centroid"])
                affinity_bonus = (
                    0.18
                    if (
                        src_spec.affinity_partner in candidate["buckets"]
                        or _BUCKET_SPECS[candidate["primary_bucket"]].affinity_partner in source_cluster["buckets"]
                    )
                    else 0.0
                )
                score = cos + affinity_bonus
                if score > best_merge_score:
                    best_merge_score = score
                    best_target_idx = idx

            target = active_clusters[best_target_idx]
            # Keep the larger volume bucket as primary_bucket
            if len(source_cluster["items"]) > len(target["items"]):
                target["primary_bucket"] = source_cluster["primary_bucket"]
                target["buckets"] = [*source_cluster["buckets"], *target["buckets"]]
            else:
                target["buckets"] = [*target["buckets"], *source_cluster["buckets"]]
            target["items"].extend(source_cluster["items"])
            target["centroid"] = _mean_vector([vec for _, vec in target["items"]])

        # Step 3: Rank descending by review_count, tie-break by lower avg_rating, then alphabetical name
        total_reviews = len(reviews)
        preliminary: list[dict[str, Any]] = []
        for cluster in active_clusters:
            revs = [r for r, _ in cluster["items"]]
            # Deterministic ordering of reviews within each theme (lowest rating first, most recent first)
            revs.sort(key=lambda r: (r.rating, -r.review_date.toordinal(), r.external_review_hash))
            count = len(revs)
            avg_r_float = sum(r.rating for r in revs) / float(count)
            buckets_list = list(dict.fromkeys(cluster["buckets"]))
            theme_name = self._format_theme_name(buckets_list)
            preliminary.append(
                {
                    "theme_name": theme_name,
                    "primary_bucket": cluster["primary_bucket"],
                    "buckets": buckets_list,
                    "reviews": revs,
                    "review_count": count,
                    "avg_rating_float": avg_r_float,
                    "avg_rating": _quantize_2dp(avg_r_float),
                    "pct_of_total": _quantize_2dp((count / float(total_reviews)) * 100.0),
                }
            )

        preliminary.sort(
            key=lambda item: (
                -item["review_count"],
                item["avg_rating_float"],
                item["theme_name"],
            )
        )

        # Step 4: Build deterministic factual summaries (+ optional LLM refinement)
        deterministic_summaries = {
            item["theme_name"]: self._build_deterministic_summary(item, total_reviews=total_reviews)
            for item in preliminary
        }
        llm_summaries, llm_confusion, llm_tel = await self._maybe_refine_summaries_with_llm(
            preliminary,
            deterministic_summaries,
        )

        themes: list[ClusteredTheme] = []
        for idx, item in enumerate(preliminary, start=1):
            t_name = item["theme_name"]
            raw_summary = llm_summaries.get(t_name) or deterministic_summaries[t_name]
            clean_summary = self._firewall.scrub(raw_summary.strip()).sanitized_text
            themes.append(
                ClusteredTheme(
                    theme_id=uuid.uuid4(),
                    theme_name=t_name,
                    domain_buckets=item["buckets"],
                    review_count=item["review_count"],
                    pct_of_total=item["pct_of_total"],
                    avg_rating=item["avg_rating"],
                    rank_order=idx,
                    is_top_three=(idx <= effective_top_k),
                    summary=clean_summary,
                    reviews=item["reviews"],
                )
            )

        top_confusion = self._extract_top_recurring_confusion(themes, llm_override=llm_confusion)
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)

        return ClusteringResult(
            themes=themes,
            total_reviews=total_reviews,
            top_confusion=top_confusion,
            telemetry={
                "latency_ms": elapsed_ms,
                "embedding_backend": emb_batch.backend,
                "prompt_tokens": llm_tel.get("prompt_tokens", 0),
                "completion_tokens": llm_tel.get("completion_tokens", 0),
                "summary_backend": llm_tel.get("backend", "deterministic_hybrid"),
            },
        )

    @staticmethod
    def _assign_single_review(
        scrubbed_text: str,
        review_vec: list[float],
        proto_vecs: dict[str, list[float]],
    ) -> str:
        best_bucket = "Orders/UI"
        best_score = -10.0

        for b_name in CANONICAL_DOMAIN_BUCKETS:
            spec = _BUCKET_SPECS[b_name]
            kw_score = 0.0
            for pat, weight in spec.keyword_patterns:
                matches = pat.findall(scrubbed_text)
                if matches:
                    kw_score += weight * (1.0 + 0.25 * min(2, len(matches) - 1))

            cos_sim = max(0.0, cosine_similarity(review_vec, proto_vecs[b_name]))
            # Hybrid score prioritizes explicit domain terminology while breaking ties/novel text via embeddings
            combined = (0.68 * kw_score) + (1.35 * cos_sim)
            if combined > best_score:
                best_score = combined
                best_bucket = b_name

        return best_bucket

    @staticmethod
    def _format_theme_name(buckets: list[str]) -> str:
        if len(buckets) == 1:
            return buckets[0]
        if len(buckets) == 2:
            return f"{buckets[0]} & {buckets[1]}"
        return f"{buckets[0]} & {buckets[1]} (+{len(buckets) - 2})"

    @staticmethod
    def _build_deterministic_summary(item: dict[str, Any], *, total_reviews: int) -> str:
        sub_counts: dict[str, int] = {}
        for b_name in item["buckets"]:
            spec = _BUCKET_SPECS[b_name]
            for rev in item["reviews"]:
                for pat, label in spec.sub_issue_labels:
                    if pat.search(rev.text_scrubbed):
                        sub_counts[label] = sub_counts.get(label, 0) + 1

        sorted_subs = [
            label
            for label, _ in sorted(sub_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
        ]
        focus_clause = (
            f"centering on {' and '.join(sorted_subs)}"
            if sorted_subs
            else f"across {item['theme_name'].lower()} workflows"
        )
        return (
            f"{item['review_count']} of {total_reviews} reviews ({item['pct_of_total']}%, "
            f"avg {item['avg_rating']}/5) reported friction {focus_clause}."
        )

    async def _maybe_refine_summaries_with_llm(
        self,
        preliminary: list[dict[str, Any]],
        fallback_summaries: dict[str, str],
    ) -> tuple[dict[str, str], tuple[str | None, str | None], dict[str, Any]]:
        if not self._enable_llm_refinement or self._model_router is None:
            return fallback_summaries, (None, None), {"backend": "deterministic_hybrid"}

        try:
            theme_digest_lines: list[str] = []
            for item in preliminary:
                sample_texts = [r.text_scrubbed[:140] for r in item["reviews"][:3]]
                theme_digest_lines.append(
                    f"- Theme: {item['theme_name']} | Count: {item['review_count']} | "
                    f"Avg Rating: {item['avg_rating']} | Samples: {sample_texts}"
                )
            prompt = (
                "Summarize each clustered Groww Play Store theme in 1 concise factual sentence "
                "(<= 22 words each, zero PII, zero investment advice) and identify the top recurring "
                "product or fee confusion title + search query.\n\n"
                + "\n".join(theme_digest_lines)
            )
            system_prompt = (
                "You are a Product Operations Analyst summarizing scrubbed Play Store review clusters. "
                "Return JSON: {\"theme_summaries\": {\"<ThemeName>\": \"1 concise sentence\"}, "
                "\"top_confusion_title\": \"...\", \"top_confusion_query\": \"...\"}."
            )
            parsed, tel = await self._model_router.complete_structured(
                "weekly_clustering",
                [{"role": "user", "content": prompt}],
                _LLMThemeSummariesOutput,
                system_prompt=system_prompt,
            )
            merged: dict[str, str] = dict(fallback_summaries)
            for t_name, llm_sum in parsed.theme_summaries.items():
                if t_name in merged and llm_sum and len(llm_sum.strip()) >= 12:
                    merged[t_name] = llm_sum.strip()

            return (
                merged,
                (parsed.top_confusion_title, parsed.top_confusion_query),
                {
                    "backend": "model_router",
                    "model": tel.model,
                    "prompt_tokens": tel.prompt_tokens,
                    "completion_tokens": tel.completion_tokens,
                    "cache_hit": tel.cache_hit,
                },
            )
        except PIILeakageException:
            raise
        except (ModelRouterError, httpx.HTTPError, ValueError, KeyError, OSError) as exc:
            logger.info(
                "Weekly clustering LLM summary unavailable (%s); using deterministic hybrid summaries.",
                exc.__class__.__name__,
            )
            return fallback_summaries, (None, None), {"backend": "deterministic_hybrid"}

    def _extract_top_recurring_confusion(
        self,
        themes: list[ClusteredTheme],
        *,
        llm_override: tuple[str | None, str | None] = (None, None),
    ) -> RecurringConfusionSignal:
        """
        Selects the highest-frequency recurring product or fee confusion across the Top 3 themes.
        Prioritizes explicit fee/policy confusion themes when tied or among top themes.
        """
        top_candidates = themes[:3] if len(themes) >= 3 else themes
        selected_theme = top_candidates[0]

        # Inspect top theme's primary canonical bucket specification
        primary_bucket = selected_theme.domain_buckets[0]
        spec = _BUCKET_SPECS.get(primary_bucket, _BUCKET_SPECS["Fees/Charges"])

        llm_title, llm_query = llm_override
        title = spec.default_confusion_title
        rag_query = spec.default_rag_query
        if llm_title and len(llm_title.strip()) >= 10:
            clean_t = self._firewall.scrub(llm_title.strip()).sanitized_text
            if len(clean_t) <= 140:
                title = clean_t
        if llm_query and len(llm_query.strip()) >= 10:
            clean_q = self._firewall.scrub(llm_query.strip()).sanitized_text
            # Keep spec keywords anchored so Tier-2 official corpus retrieval stays high-recall
            rag_query = f"{clean_q} {spec.default_rag_query}"

        return RecurringConfusionSignal(
            topic_key=spec.default_confusion_key,
            topic_title=title,
            rag_query=rag_query,
            source_theme_name=selected_theme.theme_name,
            supporting_review_count=selected_theme.review_count,
        )
