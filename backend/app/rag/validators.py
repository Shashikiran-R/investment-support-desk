from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
import re
from typing import Any, Sequence

from app.config import get_settings, load_corpus_manifest
from app.llm.model_router import ModelRouter
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import (
    OfficialSourceValidator,
    UntrustedSourceError,
    get_default_url_validator,
    normalize_canonical_url,
)


class OutputValidationError(ValueError):
    """Base exception raised when a candidate RAG output violates deterministic code guardrails."""


class SentenceBudgetError(OutputValidationError):
    """Raised when a reply draft has 0 sentences or exceeds the 3-sentence cap after compression."""


class CitationValidationError(OutputValidationError):
    """Raised when a reply draft lacks exact 1 allowlisted active-corpus citation URL."""


# Protected placeholder token used internally during abbreviation-safe sentence segmentation
_DOT_PLACEHOLDER = "\u2024"  # One Dot Leader (never appears in normal user/LLM prose)

# Case-insensitive multi-letter abbreviations ending in a period
_ABBREVIATIONS_PATTERN = re.compile(
    r"\b(?:"
    r"Rs|Re|Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|Ltd|Pvt|Co|Corp|Inc|Govt|Dept|Sec|Reg|"
    r"No|Nos|Fig|approx|min|max|avg|incl|excl|vs|v|etc|viz|cf|al|est|vol|ch|art"
    r")\.",
    re.IGNORECASE,
)

# Dotted multi-part abbreviations like e.g., i.e., p.a., w.e.f., a.m., p.m., U.S., U.K., S.E.B.I., N.A.V.
_DOTTED_INITIALISMS_PATTERN = re.compile(
    r"\b(?:e\.g\.|i\.e\.|p\.a\.|w\.e\.f\.|a\.m\.|p\.m\.|u\.s\.|u\.k\.|s\.e\.b\.i\.|n\.a\.v\.)",
    re.IGNORECASE,
)

# Decimal numbers & versions (e.g. 0.45%, 0.005%, 198.4520, v2.4.1)
_DECIMAL_DOT_PATTERN = re.compile(r"(?<=\d)\.(?=\d)")

# Numbered list prefixes like "1. " or "(1.)" at start of line or after whitespace
_LIST_NUMBER_DOT_PATTERN = re.compile(r"(?:(?<=^)|(?<=\s))(\d{1,2})\.(?=\s+[A-Z0-9])")

# URLs inside text so domain dots & path extensions never trigger sentence splits
_URL_IN_TEXT_PATTERN = re.compile(r"https?://[^\s)>\]]+", re.IGNORECASE)

# Bare official domains mentioned inline (e.g., groww.in, amfiindia.com, sebi.gov.in)
_INLINE_DOMAIN_PATTERN = re.compile(
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:in|com|org|gov\.in|co\.in)\b",
    re.IGNORECASE,
)

# Single uppercase initial followed by period and name (e.g., "M. S. Dhoni", "R. K.")
_SINGLE_INITIAL_PATTERN = re.compile(r"\b([A-Z])\.(?=\s+[A-Z])")

# Ellipsis "..."
_ELLIPSIS_PATTERN = re.compile(r"\.{2,}")

# LLM-generated footer stripper so LLMs can never spoof `Last updated:` or duplicate `Source:`
_FOOTER_LINE_PATTERN = re.compile(
    r"^\s*(?:last\s+updated\s*:.*|source\s*:.*)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

# Sentence boundary: terminal `.`, `!`, or `?` (optionally followed by closing quote/paren) followed by whitespace or EOS
_SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?])(?:(?<=[\"'”’)\]])|)(?=\s+|$)")


@dataclass(frozen=True, slots=True)
class ValidatedReplyPayload:
    draft_text: str  # Clean <=3 sentence prose body (stored in reply_drafts.draft_text)
    formatted_reply: str  # Full user-facing text with Source + programmatic Last updated footer
    sentences: list[str]
    sentence_count: int
    citation_url: str
    citation_title: str
    last_updated_date: str  # YYYY-MM-DD
    last_updated_footer: str  # "Last updated: YYYY-MM-DD"
    compressed: bool = False
    reviewer_flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class FallbackReplyPayload:
    draft_text: str
    formatted_reply: str
    sentences: list[str]
    sentence_count: int
    citation_url: str
    citation_title: str
    last_updated_date: str
    last_updated_footer: str
    attempted_docs: list[str]
    supported_categories: list[dict[str, Any]]
    reviewer_flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def strip_footer_lines(text: str) -> str:
    """Strips any trailing or LLM-invented `Source:` / `Last updated:` lines before validation."""
    if not text:
        return ""
    without_footer = _FOOTER_LINE_PATTERN.sub("", text)
    return re.sub(r"\n{2,}", "\n", without_footer).strip()


def split_sentences(text: str) -> list[str]:
    """
    Abbreviation-safe sentence splitter tuned for Indian financial & SEBI/AMFI prose:
      - Preserves `Rs.`, `Re.`, `Ltd.`, `e.g.`, `i.e.`, `p.a.`, `w.e.f.`, `vs.`, `approx.`, `min.`, `SEBI`, etc.
      - Preserves decimals & basis points (`0.45%`, `0.005%`, `Rs. 198.45`, `3.00 p.m.`).
      - Preserves inline URLs (`https://groww.in/...`) and domain names (`amfiindia.com`).
      - Strips any `Source:` / `Last updated:` footer lines before segmenting prose sentences.
    """
    cleaned = strip_footer_lines(text)
    if not cleaned:
        return []

    # Collapse internal newlines into spaces for uniform prose segmentation
    working = re.sub(r"\s+", " ", cleaned).strip()

    # 1. Protect URLs and inline domain names
    working = _URL_IN_TEXT_PATTERN.sub(lambda m: m.group(0).replace(".", _DOT_PLACEHOLDER), working)
    working = _INLINE_DOMAIN_PATTERN.sub(lambda m: m.group(0).replace(".", _DOT_PLACEHOLDER), working)

    # 2. Protect ellipses ("...")
    working = _ELLIPSIS_PATTERN.sub(lambda m: _DOT_PLACEHOLDER * len(m.group(0)), working)

    # 3. Protect dotted initialisms (e.g., i.e., p.a., w.e.f., a.m., p.m., U.S.)
    working = _DOTTED_INITIALISMS_PATTERN.sub(
        lambda m: m.group(0).replace(".", _DOT_PLACEHOLDER),
        working,
    )

    # 4. Protect financial & honorific abbreviations (Rs., Ltd., Pvt., Dr., approx., min., etc.)
    working = _ABBREVIATIONS_PATTERN.sub(
        lambda m: m.group(0)[:-1] + _DOT_PLACEHOLDER,
        working,
    )

    # 5. Protect decimal numbers (0.45%, 0.005%, 198.45)
    working = _DECIMAL_DOT_PATTERN.sub(_DOT_PLACEHOLDER, working)

    # 6. Protect numbered list markers ("1. ", "2. ") and single uppercase initials ("R. K.")
    working = _LIST_NUMBER_DOT_PATTERN.sub(rf"\1{_DOT_PLACEHOLDER}", working)
    working = _SINGLE_INITIAL_PATTERN.sub(rf"\1{_DOT_PLACEHOLDER}", working)

    raw_parts = _SENTENCE_SPLIT_PATTERN.split(working)
    sentences: list[str] = []
    for part in raw_parts:
        restored = part.replace(_DOT_PLACEHOLDER, ".").strip()
        if restored:
            sentences.append(restored)
    return sentences


def count_sentences(text: str) -> int:
    """Returns exact abbreviation-safe sentence count (excluding metadata footer lines)."""
    return len(split_sentences(text))


def _sentence_fact_density(sentence: str) -> tuple[int, int]:
    """Scores sentences by numeric/financial fact density so deterministic compression retains core facts."""
    numbers = len(re.findall(r"\d+(?:\.\d+)?%?", sentence))
    domain_hits = len(
        re.findall(
            r"\b(?:exit load|expense ratio|ter|nav|rs\.?|sip|lock-in|isin|nse|bse|t\+[123]|kyc|stamp duty|cut-off|nil)\b",
            sentence,
            re.IGNORECASE,
        )
    )
    return (numbers * 3 + domain_hits * 2, -len(sentence))


def compress_to_sentence_budget(
    text_or_sentences: str | Sequence[str],
    *,
    max_sentences: int = 3,
    max_merged_words: int = 85,
) -> tuple[list[str], bool]:
    """
    Deterministic single-pass sentence compression fallback:
      - If already `1 <= len(sentences) <= max_sentences`, returns unchanged (`compressed=False`).
      - If `> max_sentences` and total word count is compact (`<= max_merged_words`), merges trailing
        overflow clauses cleanly with `; ` into sentence `max_sentences`.
      - Otherwise selects the top `max_sentences` fact-bearing sentences in original narrative order.
    """
    if isinstance(text_or_sentences, str):
        sentences = split_sentences(text_or_sentences)
    else:
        expanded: list[str] = []
        for item in text_or_sentences:
            expanded.extend(split_sentences(str(item)))
        sentences = expanded

    if len(sentences) <= max_sentences:
        return sentences, False

    total_words = sum(len(s.split()) for s in sentences)
    if total_words <= max_merged_words and max_sentences >= 1:
        kept_head = list(sentences[: max_sentences - 1])
        tail_clauses: list[str] = []
        for idx, tail_s in enumerate(sentences[max_sentences - 1 :]):
            trimmed = tail_s.rstrip(".!?").strip()
            if idx > 0 and trimmed and trimmed[0].isupper() and not trimmed.startswith(("HDFC", "SBI", "ICICI", "AMFI", "SEBI", "NSE", "BSE", "ISIN", "NAV", "SIP", "TER", "UPI", "KYC", "CDSL", "Rs")):
                trimmed = trimmed[0].lower() + trimmed[1:]
            if trimmed:
                tail_clauses.append(trimmed)
        merged_tail = "; ".join(tail_clauses) + "."
        candidate = [*kept_head, merged_tail]
        if len(split_sentences(" ".join(candidate))) <= max_sentences:
            return split_sentences(" ".join(candidate)), True

    # Fact-density selection preserving original sentence ordering
    indexed = list(enumerate(sentences))
    # Always keep sentence 0 (primary direct answer) + highest fact-density remaining sentences
    remaining_ranked = sorted(
        indexed[1:],
        key=lambda pair: _sentence_fact_density(pair[1]),
        reverse=True,
    )
    chosen_indices = sorted([0, *[idx for idx, _ in remaining_ranked[: max_sentences - 1]]])
    pruned = [sentences[i] for i in chosen_indices]
    return split_sentences(" ".join(pruned))[:max_sentences], True


async def compress_to_sentence_budget_async(
    text_or_sentences: str | Sequence[str],
    *,
    model_router: ModelRouter | None = None,
    max_sentences: int = 3,
) -> tuple[list[str], bool]:
    """
    Async single-pass compression fallback:
      1. Attempts 1 concise LLM tightening pass via `rag_synthesizer` (`temperature=0.0`) when configured.
      2. Guarantees deterministic fallback via `compress_to_sentence_budget` if LLM is offline or still > cap.
    """
    raw_text = (
        text_or_sentences
        if isinstance(text_or_sentences, str)
        else " ".join(str(s).strip() for s in text_or_sentences if str(s).strip())
    )
    initial_sentences = split_sentences(raw_text)
    if len(initial_sentences) <= max_sentences:
        return initial_sentences, False

    if model_router is not None:
        try:
            prompt = (
                f"Compress the following factual financial support draft into AT MOST {max_sentences} "
                "concise sentences while preserving every exact number, percentage, Rs. figure, and condition. "
                "Return JSON: {\"compressed_text\": \"...\"}\n\n"
                f"Draft:\n{' '.join(initial_sentences)}"
            )
            resp = await model_router.complete(
                "rag_synthesizer",
                [{"role": "user", "content": prompt}],
                temperature=0.0,
                expect_json=True,
            )
            if resp.parsed_json and isinstance(resp.parsed_json.get("compressed_text"), str):
                llm_sentences = split_sentences(resp.parsed_json["compressed_text"])
                if 1 <= len(llm_sentences) <= max_sentences:
                    return llm_sentences, True
        except PIILeakageException:
            raise
        except Exception:
            pass

    return compress_to_sentence_budget(initial_sentences, max_sentences=max_sentences)


def validate_single_citation(
    citations: str | Sequence[str],
    *,
    draft_body: str | None = None,
    active_corpus_urls: set[str] | frozenset[str] | None = None,
    url_validator: OfficialSourceValidator | None = None,
) -> str:
    """
    Enforces the Exact-1 Official Citation Rule (`detailed-architecture.md` Section 3.2 & 3.3):
      - `citations` must contain strictly 1 URL (`len == 1`).
      - That URL must pass `OfficialSourceValidator.validate_citation_url` against `allowlist_domains.yaml`
        AND active corpus / live-feed URLs (`corpus_manifest.yaml` or `active_corpus_urls`).
      - If `draft_body` contains inline URLs, verifies zero unapproved or secondary conflicting URLs appear.
    """
    validator = url_validator or get_default_url_validator()

    if isinstance(citations, str):
        url_list = [citations.strip()] if citations.strip() else []
    else:
        url_list = [str(u).strip() for u in citations if str(u).strip()]

    if len(url_list) == 0:
        raise CitationValidationError("Reply draft must carry exactly 1 official citation URL; received 0.")
    if len(url_list) > 1:
        raise CitationValidationError(
            f"Reply draft must carry exactly 1 official citation URL; received {len(url_list)} URLs."
        )

    try:
        validated = validator.validate_citation_url(
            url_list[0],
            active_corpus_urls=active_corpus_urls,
        )
    except UntrustedSourceError as exc:
        raise CitationValidationError(
            f"Invalid or untrusted citation URL '{url_list[0]}': {exc}"
        ) from exc

    if draft_body:
        cleaned_body = strip_footer_lines(draft_body)
        inline_urls = [u.rstrip(".,;:)]\"'") for u in _URL_IN_TEXT_PATTERN.findall(cleaned_body)]
        for inline_u in inline_urls:
            try:
                v_inline = validator.validate_citation_url(
                    inline_u,
                    active_corpus_urls=active_corpus_urls,
                )
            except UntrustedSourceError as exc:
                raise CitationValidationError(
                    f"Draft body contains untrusted or unverified inline URL '{inline_u}': {exc}"
                ) from exc
            if v_inline.normalized_url != validated.normalized_url:
                raise CitationValidationError(
                    f"Draft body contains a second conflicting URL '{inline_u}' alongside primary citation '{validated.url}'."
                )

    return validated.url


def normalize_iso_date(source_last_checked_at: date | datetime | str) -> str:
    """Deterministically normalizes `source.last_checked_at` into `YYYY-MM-DD`."""
    if isinstance(source_last_checked_at, datetime):
        return source_last_checked_at.date().isoformat()
    if isinstance(source_last_checked_at, date):
        return source_last_checked_at.isoformat()
    raw = str(source_last_checked_at).strip()
    if len(raw) >= 10:
        candidate = raw[:10]
        # Validate ISO YYYY-MM-DD format
        return date.fromisoformat(candidate).isoformat()
    raise OutputValidationError(f"Cannot derive YYYY-MM-DD date from '{source_last_checked_at!r}'.")


def format_last_updated_footer(source_last_checked_at: date | datetime | str) -> str:
    """Programmatically builds `Last updated: YYYY-MM-DD` (never LLM-generated)."""
    iso_date = normalize_iso_date(source_last_checked_at)
    return f"Last updated: {iso_date}"


def validate_and_format_reply(
    draft_text_or_sentences: str | Sequence[str],
    *,
    citation_url: str | Sequence[str],
    citation_title: str,
    source_last_checked_at: date | datetime | str,
    active_corpus_urls: set[str] | frozenset[str] | None = None,
    max_sentences: int | None = None,
    auto_compress: bool = True,
    existing_flags: Sequence[str] | None = None,
    url_validator: OfficialSourceValidator | None = None,
    pii_firewall: PIIFirewall | None = None,
) -> ValidatedReplyPayload:
    """
    Final deterministic output barrier assembling a compliant reply payload:
      1. Zero-PII verification on outbound text.
      2. Abbreviation-safe sentence count check (`1 <= sentences <= 3`) with optional single-pass compression.
      3. Exact-1 allowlisted active-corpus citation URL check.
      4. Programmatic injection of `Source: ...` and `Last updated: YYYY-MM-DD` derived from `source.last_checked_at`.
    """
    settings = get_settings()
    cap = max_sentences or settings.max_reply_sentences
    fw = pii_firewall or get_default_pii_firewall()
    flags = list(existing_flags or [])

    raw_body = (
        draft_text_or_sentences
        if isinstance(draft_text_or_sentences, str)
        else " ".join(str(s).strip() for s in draft_text_or_sentences if str(s).strip())
    )
    clean_body = strip_footer_lines(raw_body)

    # 1. Zero-PII check
    pii_scan = fw.scan(clean_body)
    if pii_scan.contains_pii:
        raise PIILeakageException(
            boundary="rag_output_validator",
            field_name="draft_text",
            categories=pii_scan.detected_categories,
        )

    # 2. Exact 1 verified citation URL
    verified_url = validate_single_citation(
        citation_url,
        draft_body=clean_body,
        active_corpus_urls=active_corpus_urls,
        url_validator=url_validator,
    )

    # 3. Sentence budget check + single-pass compression fallback
    sentences = split_sentences(clean_body)
    if not sentences:
        raise SentenceBudgetError("Reply draft cannot be empty (0 sentences).")

    was_compressed = False
    if len(sentences) > cap:
        if auto_compress:
            sentences, was_compressed = compress_to_sentence_budget(sentences, max_sentences=cap)
        if len(sentences) > cap:
            if "REVIEW_REQUIRED_LENGTH" not in flags:
                flags.append("REVIEW_REQUIRED_LENGTH")
            raise SentenceBudgetError(
                f"Reply draft has {len(sentences)} sentences, exceeding hard cap of {cap} sentences."
            )

    joined_prose = " ".join(sentences)
    iso_date = normalize_iso_date(source_last_checked_at)
    footer = f"Last updated: {iso_date}"
    clean_title = citation_title.strip() or "Official Corpus Source"
    formatted = f"{joined_prose}\n\nSource: {clean_title} ({verified_url})\n{footer}"

    return ValidatedReplyPayload(
        draft_text=joined_prose,
        formatted_reply=formatted,
        sentences=sentences,
        sentence_count=len(sentences),
        citation_url=verified_url,
        citation_title=clean_title,
        last_updated_date=iso_date,
        last_updated_footer=footer,
        compressed=was_compressed,
        reviewer_flags=flags,
    )


def get_supported_data_categories(
    corpus_manifest: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """
    Returns structured metadata for the 4 supported official data categories:
      1. Mutual Fund Facts & Live NAVs
      2. Stock Profiles & Live Quotes
      3. Groww Platform & App Troubleshooting
      4. SEBI / AMFI Regulatory & Fee Rules
    """
    manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
    categories = list(manifest.get("supported_data_categories", []))
    if len(categories) != 4:
        raise OutputValidationError(
            f"Expected exactly 4 supported_data_categories in corpus_manifest.yaml, found {len(categories)}."
        )
    return categories


def build_capability_fallback(
    attempted_docs: Sequence[str] | None = None,
    *,
    fallback_citation_url: str = "https://www.amfiindia.com/investor-corner/knowledge-center/FAQs.html",
    fallback_citation_title: str = "AMFI Frequently Asked Questions on Mutual Funds, SIPs & Taxation",
    source_last_checked_at: date | datetime | str | None = None,
    active_corpus_urls: set[str] | frozenset[str] | None = None,
    corpus_manifest: dict[str, Any] | None = None,
    url_validator: OfficialSourceValidator | None = None,
    pii_firewall: PIIFirewall | None = None,
) -> FallbackReplyPayload:
    """
    Capability-Guided Fallback Builder (`detailed-architecture.md` Section 4.3 Step 4):
      - Explicitly states that verified official context does not cover the query.
      - Lists the exact `attempted_docs` searched.
      - Names all 4 supported data categories in concise <=3-sentence prose AND attaches full
        structured metadata for the 4 categories so the Web UI renders recovery category cards.
    """
    categories = get_supported_data_categories(corpus_manifest)
    category_labels = [str(cat["label"]) for cat in categories]

    cleaned_docs: list[str] = []
    for doc_name in attempted_docs or []:
        # Strip trailing periods inside document titles so sentence segmentation stays exact
        normalized_doc = str(doc_name).strip().rstrip(".")
        if normalized_doc and normalized_doc not in cleaned_docs:
            cleaned_docs.append(normalized_doc)

    if not cleaned_docs:
        cleaned_docs = [fallback_citation_title]

    docs_display = "; ".join(cleaned_docs[:4])
    cat_display = (
        f"{category_labels[0]}, {category_labels[1]}, "
        f"{category_labels[2]}, and {category_labels[3]}"
    )

    sentence_1 = (
        f"I do not have verified official context to answer this question after searching "
        f"our official sources ({docs_display})."
    )
    sentence_2 = (
        f"This support desk answers facts-only queries across four official categories: {cat_display}."
    )

    checked_dt = source_last_checked_at or date.today()
    effective_pool = active_corpus_urls
    if effective_pool is not None and normalize_canonical_url(fallback_citation_url) not in {
        normalize_canonical_url(u) for u in effective_pool
    }:
        effective_pool = set(effective_pool) | {fallback_citation_url}

    validated = validate_and_format_reply(
        [sentence_1, sentence_2],
        citation_url=fallback_citation_url,
        citation_title=fallback_citation_title,
        source_last_checked_at=checked_dt,
        active_corpus_urls=effective_pool,
        auto_compress=False,
        existing_flags=["Fallback: Not covered in official docs"],
        url_validator=url_validator,
        pii_firewall=pii_firewall,
    )

    return FallbackReplyPayload(
        draft_text=validated.draft_text,
        formatted_reply=validated.formatted_reply,
        sentences=validated.sentences,
        sentence_count=validated.sentence_count,
        citation_url=validated.citation_url,
        citation_title=validated.citation_title,
        last_updated_date=validated.last_updated_date,
        last_updated_footer=validated.last_updated_footer,
        attempted_docs=cleaned_docs,
        supported_categories=categories,
        reviewer_flags=validated.reviewer_flags,
    )
