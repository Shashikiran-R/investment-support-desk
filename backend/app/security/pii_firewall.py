from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from typing import Any


class PIICategory(StrEnum):
    PAN = "PAN"
    AADHAAR = "AADHAAR"
    BANK_ACCOUNT = "BANK_ACCOUNT"
    IFSC = "IFSC"
    OTP_PIN = "OTP_PIN"
    PHONE = "PHONE"
    EMAIL = "EMAIL"
    CONTEXTUAL_PII = "CONTEXTUAL_PII"


class PIIMode(StrEnum):
    """Strict enforcement modes per detailed-architecture.md Section 3.1."""

    REJECT_AND_STUB = "REJECT_AND_STUB"  # Response Loop: hard refuse + redacted stub (never store raw)
    SCRUB_INLINE = "SCRUB_INLINE"  # Play Store CSV & log scrubbing: replace inline with [REDACTED_*]


PII_PLACEHOLDERS: dict[PIICategory, str] = {
    PIICategory.PAN: "[REDACTED_PAN]",
    PIICategory.AADHAAR: "[REDACTED_AADHAAR]",
    PIICategory.BANK_ACCOUNT: "[REDACTED_ACCOUNT]",
    PIICategory.IFSC: "[REDACTED_IFSC]",
    PIICategory.OTP_PIN: "[REDACTED_OTP]",
    PIICategory.PHONE: "[REDACTED_PHONE]",
    PIICategory.EMAIL: "[REDACTED_EMAIL]",
    PIICategory.CONTEXTUAL_PII: "[REDACTED_PII]",
}

PII_REFUSAL_TEMPLATE = (
    "For your security and privacy, we cannot process messages containing personal or sensitive "
    "identifiers (such as PAN, Aadhaar, bank account/folio numbers, IFSC, OTP/PIN, phone numbers, "
    "or email addresses). Please re-submit your factual mutual fund, stock, or Groww platform "
    "question without any personal identifiers."
)

# ------------------------------------------------------------------------------
# Verhoeff Checksum Tables (Dihedral Group D5) for Indian Aadhaar Validation
# ------------------------------------------------------------------------------
_VERHOEFF_D: tuple[tuple[int, ...], ...] = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)

_VERHOEFF_P: tuple[tuple[int, ...], ...] = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)

_VERHOEFF_INV: tuple[int, ...] = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def verify_verhoeff(raw_number: str) -> bool:
    """Validates an Indian 12-digit Aadhaar number using the official Verhoeff checksum."""
    digits = re.sub(r"[\s._-]+", "", raw_number)
    if len(digits) != 12 or not digits.isdigit() or digits[0] in ("0", "1"):
        return False
    checksum = 0
    for idx, ch in enumerate(reversed(digits)):
        checksum = _VERHOEFF_D[checksum][_VERHOEFF_P[idx % 8][ord(ch) - 48]]
    return checksum == 0


def generate_verhoeff_aadhaar(prefix_11_digits: str) -> str:
    """Computes the valid 12th Verhoeff check digit for an 11-digit prefix ([2-9]\\d{10})."""
    digits = re.sub(r"[\s._-]+", "", prefix_11_digits)
    if len(digits) != 11 or not digits.isdigit() or digits[0] in ("0", "1"):
        raise ValueError("Aadhaar prefix must be 11 digits starting with 2-9.")
    checksum = 0
    for idx, ch in enumerate(reversed(digits)):
        checksum = _VERHOEFF_D[checksum][_VERHOEFF_P[(idx + 1) % 8][ord(ch) - 48]]
    return f"{digits}{_VERHOEFF_INV[checksum]}"


@dataclass(frozen=True, slots=True)
class PIIDetectionSpan:
    """Metadata-only detection record. Intentionally NEVER stores raw PII characters."""

    category: PIICategory
    start: int
    end: int
    placeholder: str
    detector_layer: str  # "L1_REGEX_CHECKSUM" | "L2_CONTEXTUAL_NER"
    verhoeff_valid: bool | None = None


@dataclass(frozen=True, slots=True)
class PIIScanResult:
    """Immutable scan outcome safe to log or inspect (contains zero raw PII)."""

    contains_pii: bool
    blocked: bool
    mode: PIIMode
    sanitized_text: str
    stub_text: str
    detected_categories: tuple[PIICategory, ...] = field(default_factory=tuple)
    spans: tuple[PIIDetectionSpan, ...] = field(default_factory=tuple)
    refusal_message: str | None = None


# ------------------------------------------------------------------------------
# Layer 1 Compiled Deterministic Patterns
# ------------------------------------------------------------------------------

# Canonical UUID (8-4-4-4-12 hex), SHA-256 (64-char hex), and ISO-8601 calendar dates (YYYY-MM-DD)
# excluded from PII false positives (e.g. "date=2026-12-17 | text=CDSL TPIN...")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_SHA256_HEX_RE = re.compile(r"\b[0-9a-fA-F]{64}\b")
_ISO_CALENDAR_DATE_RE = re.compile(
    r"\b(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b"
)

# PAN: 5 letters + 4 digits + 1 letter (supports plain, spaced, hyphenated, underscore, and char-spaced)
_PAN_COMPACT_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]{5}[\s._-]{0,2}[0-9]{4}[\s._-]{0,2}[A-Za-z](?![A-Za-z0-9])"
)
_PAN_CHAR_SPACED_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z][\s._-]+){4}[A-Za-z][\s._-]+(?:[0-9][\s._-]+){3}[0-9][\s._-]+[A-Za-z](?![A-Za-z0-9])"
)

# IFSC: 4 letters + literal '0' + 6 alphanumeric characters
_IFSC_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{4}0[A-Za-z0-9]{6}(?![A-Za-z0-9])")

# Aadhaar: 12 digits starting with [2-9], grouped 4-4-4, plain 12-digit, or char-spaced
_AADHAAR_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?:[2-9]\d{3}[\s._-]?\d{4}[\s._-]?\d{4}|[2-9](?:[\s._-]\d){11})(?![A-Za-z0-9-])"
)
_AADHAAR_KEYWORDS_RE = re.compile(
    r"\b(?:aadhaar|aadhar|uidai|uid|vid|kyc\s*id|aadhaar\s*no|aadhar\s*no)\b",
    re.IGNORECASE,
)

# Bank Account / Folio / Demat BO ID: 9-18 digits (including spaced/hyphenated groups) near account keywords
_ACCOUNT_NUMBER_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9-])\d(?:[\s._-]?\d){8,17}(?![A-Za-z0-9-])"
)
_ACCOUNT_KEYWORDS_RE = re.compile(
    r"\b(?:a/c|acct|account|acc\s*no|acc\s*number|bank|ifsc|folio|demat|bo\s*id|beneficiary|cdsl|nsdl|client\s*id|saving|savings|current\s*account)\b",
    re.IGNORECASE,
)

# Currency prefix guard so large monetary figures like "Rs 250000000000" do not false-positive
_CURRENCY_PREFIX_RE = re.compile(r"(?:rs\.?|inr|₹|\$)\s*$", re.IGNORECASE)

# OTP / PIN / MPIN: 4-8 digits (plain or spaced/hyphenated) in proximity to OTP/PIN keywords
_OTP_FORWARD_RE = re.compile(
    r"\b(?P<kw>otp|one[\s-]time[\s-]password|mpin|tpin|pin(?!\s*code)|passcode|verification\s*code|security\s*code|auth(?:entication)?\s*code|secret\s*code)\b"
    r"(?P<sep>[^\n\d]{0,32}?)"
    r"(?P<code>(?<!\d)\d(?:[\s-]?\d){3,7}(?!\d|\s*[-–]?\s*digit|%))",
    re.IGNORECASE,
)
_OTP_REVERSE_RE = re.compile(
    r"(?P<code>(?<!\d)\d(?:[\s-]?\d){3,7}(?!\d|\s*[-–]?\s*digit|%))"
    r"(?P<sep>[^\n\d]{1,25}?)"
    r"\b(?P<kw>otp|one[\s-]time[\s-]password|mpin|tpin|passcode|verification\s*code|security\s*code)\b",
    re.IGNORECASE,
)
_CALENDAR_YEAR_IN_SEP_RE = re.compile(r"\bin\s*$", re.IGNORECASE)

# Indian Mobile Phone: optional +91 / 91 / 0 prefix + 10 digits starting with [6-9]
_INDIAN_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?:\+91[\s._-]?|91[\s._-]|0)?[6-9](?:\d{4}[\s._-]?\d{5}|\d{2}[\s._-]\d{3}[\s._-]\d{4}|\d{9})(?![A-Za-z0-9-])"
)

# Standard Email & Obfuscated Email ("user [at] domain [dot] com")
# Excludes '.' from the trailing negative lookahead so emails at the end of a sentence ("...at user@gmail.com.")
# are always captured cleanly without absorbing trailing punctuation.
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z0-9_%+-])"
)
_OBFUSCATED_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+\s*(?:\[at\]|\(at\)|\bat\b)\s*[A-Za-z0-9.-]+\s*(?:\[dot\]|\(dot\))\s*[A-Za-z]{2,}\b",
    re.IGNORECASE,
)

# Layer 2 Contextual Obfuscation Patterns (e.g., word-digit or masked identifiers with explicit labels)
_OBFUSCATED_UPI_VPA_RE = re.compile(
    r"(?<![A-Za-z0-9._-])(?:upi(?:\s*id)?[^\nA-Za-z0-9]{1,12})?[A-Za-z0-9._-]{3,}@(?:okaxis|okhdfcbank|okicici|oksbi|ybl|paytm|ibl|axl|apl|upi)\b",
    re.IGNORECASE,
)

_NUMBER_WORDS: dict[str, str] = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}
_WORD_DIGIT_SEQ_RE = re.compile(
    r"\b(?:(?:zero|one|two|three|four|five|six|seven|eight|nine)[\s,-]+){3,17}"
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine)\b",
    re.IGNORECASE,
)

# Priority order when deduplicating overlapping spans (higher specificity wins)
_CATEGORY_PRIORITY: dict[PIICategory, int] = {
    PIICategory.PAN: 100,
    PIICategory.IFSC: 95,
    PIICategory.AADHAAR: 90,
    PIICategory.BANK_ACCOUNT: 85,
    PIICategory.EMAIL: 80,
    PIICategory.PHONE: 75,
    PIICategory.OTP_PIN: 70,
    PIICategory.CONTEXTUAL_PII: 60,
}


class PIIFirewall:
    """
    4-Layer Zero-PII Security Firewall (detailed-architecture.md Section 3.1).
      - Layer 1: Deterministic Regex + Verhoeff Checksum + Keyword Proximity
      - Layer 2: Optional Microsoft Presidio NER + Contextual Obfuscation Scanner
      - Modes: REJECT_AND_STUB (Response Loop) and SCRUB_INLINE (Weekly CSV & Logs)
    """

    def __init__(
        self,
        *,
        enable_presidio: bool = False,
        allowed_emails: set[str] | None = None,
    ) -> None:
        self._enable_presidio = enable_presidio
        self._allowed_emails = {e.lower().strip() for e in (allowed_emails or set()) if e}
        self._presidio_analyzer: Any = None
        if self._enable_presidio:
            self._presidio_analyzer = self._try_load_presidio()

    @staticmethod
    def _try_load_presidio() -> Any:
        try:
            from presidio_analyzer import AnalyzerEngine  # type: ignore[import-not-found]

            return AnalyzerEngine()
        except Exception:
            return None

    def scan(
        self,
        text: str,
        *,
        mode: PIIMode = PIIMode.REJECT_AND_STUB,
    ) -> PIIScanResult:
        """Scans text across Layer 1 & Layer 2 without retaining raw PII values in results."""
        if not text:
            return PIIScanResult(
                contains_pii=False,
                blocked=False,
                mode=mode,
                sanitized_text="",
                stub_text="",
            )

        raw_spans: list[PIIDetectionSpan] = []
        raw_spans.extend(self._scan_layer1_deterministic(text))
        raw_spans.extend(self._scan_layer2_contextual(text))

        # Exclude spans falling inside canonical UUIDs, 64-char SHA-256 hex digests, or ISO calendar dates
        safe_system_tokens = (
            [m.span() for m in _UUID_RE.finditer(text)]
            + [m.span() for m in _SHA256_HEX_RE.finditer(text)]
            + [m.span() for m in _ISO_CALENDAR_DATE_RE.finditer(text)]
        )
        if safe_system_tokens:
            raw_spans = [
                sp
                for sp in raw_spans
                if not any(sp.start >= tok_s and sp.end <= tok_e for tok_s, tok_e in safe_system_tokens)
            ]

        merged_spans = self._resolve_overlaps(raw_spans)
        if not merged_spans:
            return PIIScanResult(
                contains_pii=False,
                blocked=False,
                mode=mode,
                sanitized_text=text,
                stub_text=text,
            )

        scrubbed = self._apply_replacements(text, merged_spans)
        ordered_categories: list[PIICategory] = []
        for sp in merged_spans:
            if sp.category not in ordered_categories:
                ordered_categories.append(sp.category)

        cat_tuple = tuple(ordered_categories)
        cat_labels = ", ".join(c.value for c in cat_tuple)
        stub = f"[PII_BLOCKED_STUB categories={cat_labels}]"

        if mode == PIIMode.REJECT_AND_STUB:
            return PIIScanResult(
                contains_pii=True,
                blocked=True,
                mode=mode,
                sanitized_text=stub,
                stub_text=stub,
                detected_categories=cat_tuple,
                spans=tuple(merged_spans),
                refusal_message=PII_REFUSAL_TEMPLATE,
            )

        return PIIScanResult(
            contains_pii=True,
            blocked=False,
            mode=mode,
            sanitized_text=scrubbed,
            stub_text=stub,
            detected_categories=cat_tuple,
            spans=tuple(merged_spans),
            refusal_message=None,
        )

    def scrub_inline(self, text: str) -> tuple[str, bool, tuple[PIICategory, ...]]:
        """Convenience helper for Play Store CSV rows & log sanitization."""
        res = self.scan(text, mode=PIIMode.SCRUB_INLINE)
        return res.sanitized_text, res.contains_pii, res.detected_categories

    def scrub(self, text: str) -> PIIScanResult:
        """Runs inline scrubbing mode returning the full PIIScanResult."""
        return self.scan(text, mode=PIIMode.SCRUB_INLINE)

    def reject_or_pass(self, text: str) -> PIIScanResult:
        """Runs strict REJECT_AND_STUB mode for Response Loop investor inputs."""
        return self.scan(text, mode=PIIMode.REJECT_AND_STUB)

    def is_clean(self, text: str) -> bool:
        """Returns True iff zero PII spans are detected."""
        return not self.scan(text, mode=PIIMode.SCRUB_INLINE).contains_pii

    # --------------------------------------------------------------------------
    # Layer 1: Deterministic Regex, Checksum & Proximity Rules
    # --------------------------------------------------------------------------
    def _scan_layer1_deterministic(self, text: str) -> list[PIIDetectionSpan]:
        spans: list[PIIDetectionSpan] = []

        # 1. PAN Card (compact & char-spaced)
        for pattern in (_PAN_COMPACT_RE, _PAN_CHAR_SPACED_RE):
            for match in pattern.finditer(text):
                spans.append(
                    PIIDetectionSpan(
                        category=PIICategory.PAN,
                        start=match.start(),
                        end=match.end(),
                        placeholder=PII_PLACEHOLDERS[PIICategory.PAN],
                        detector_layer="L1_REGEX_CHECKSUM",
                    )
                )

        # 2. IFSC Code
        for match in _IFSC_RE.finditer(text):
            spans.append(
                PIIDetectionSpan(
                    category=PIICategory.IFSC,
                    start=match.start(),
                    end=match.end(),
                    placeholder=PII_PLACEHOLDERS[PIICategory.IFSC],
                    detector_layer="L1_REGEX_CHECKSUM",
                )
            )

        # 3. Email Address (excluding explicitly allowlisted internal system emails if configured)
        for match in _EMAIL_RE.finditer(text):
            candidate_lower = match.group(0).lower().strip()
            if candidate_lower in self._allowed_emails:
                continue
            spans.append(
                PIIDetectionSpan(
                    category=PIICategory.EMAIL,
                    start=match.start(),
                    end=match.end(),
                    placeholder=PII_PLACEHOLDERS[PIICategory.EMAIL],
                    detector_layer="L1_REGEX_CHECKSUM",
                )
            )

        # 4. Aadhaar Number (12 digits starting [2-9]: Verhoeff checksum + keyword/grouping/non-currency)
        for match in _AADHAAR_CANDIDATE_RE.finditer(text):
            start, end = match.start(), match.end()
            prefix_window = text[max(0, start - 12) : start]
            if _CURRENCY_PREFIX_RE.search(prefix_window):
                continue

            raw_candidate = match.group(0)
            digits_only = re.sub(r"\D", "", raw_candidate)
            if len(digits_only) != 12:
                continue

            verhoeff_ok = verify_verhoeff(digits_only)
            context_window = text[max(0, start - 65) : min(len(text), end + 65)]
            has_aadhaar_kw = bool(_AADHAAR_KEYWORDS_RE.search(context_window))
            has_account_kw = bool(_ACCOUNT_KEYWORDS_RE.search(context_window))

            # If explicitly labeled as an account/folio (and NOT labeled Aadhaar and NOT Verhoeff-valid),
            # let the Bank Account rule claim it as [REDACTED_ACCOUNT].
            if has_account_kw and not has_aadhaar_kw and not verhoeff_ok:
                continue

            spans.append(
                PIIDetectionSpan(
                    category=PIICategory.AADHAAR,
                    start=start,
                    end=end,
                    placeholder=PII_PLACEHOLDERS[PIICategory.AADHAAR],
                    detector_layer="L1_REGEX_CHECKSUM",
                    verhoeff_valid=verhoeff_ok,
                )
            )

        # 5. Bank Account / Folio / Demat BO ID (9-18 digits in proximity to banking/folio keywords)
        for match in _ACCOUNT_NUMBER_CANDIDATE_RE.finditer(text):
            start, end = match.start(), match.end()
            prefix_window = text[max(0, start - 12) : start]
            if _CURRENCY_PREFIX_RE.search(prefix_window):
                continue

            digits_only = re.sub(r"\D", "", match.group(0))
            if not (9 <= len(digits_only) <= 18):
                continue

            context_window = text[max(0, start - 65) : min(len(text), end + 65)]
            if _ACCOUNT_KEYWORDS_RE.search(context_window) and not _AADHAAR_KEYWORDS_RE.search(
                text[max(0, start - 25) : start]
            ):
                spans.append(
                    PIIDetectionSpan(
                        category=PIICategory.BANK_ACCOUNT,
                        start=start,
                        end=end,
                        placeholder=PII_PLACEHOLDERS[PIICategory.BANK_ACCOUNT],
                        detector_layer="L1_REGEX_CHECKSUM",
                    )
                )

        # 6. Indian Mobile Phone (+91 / 0 / 10-digit [6-9]XXXXXXXXX)
        for match in _INDIAN_PHONE_RE.finditer(text):
            start, end = match.start(), match.end()
            prefix_window = text[max(0, start - 12) : start]
            if _CURRENCY_PREFIX_RE.search(prefix_window):
                continue
            spans.append(
                PIIDetectionSpan(
                    category=PIICategory.PHONE,
                    start=start,
                    end=end,
                    placeholder=PII_PLACEHOLDERS[PIICategory.PHONE],
                    detector_layer="L1_REGEX_CHECKSUM",
                )
            )

        # 7. OTP / PIN / MPIN (4-8 digits in close proximity to OTP/PIN keywords)
        for match in _OTP_FORWARD_RE.finditer(text):
            code_start, code_end = match.span("code")
            code_digits = re.sub(r"\D", "", match.group("code"))
            if not (4 <= len(code_digits) <= 8):
                continue
            sep_text = match.group("sep")
            if len(code_digits) == 4 and code_digits.startswith("202") and _CALENDAR_YEAR_IN_SEP_RE.search(sep_text):
                continue
            spans.append(
                PIIDetectionSpan(
                    category=PIICategory.OTP_PIN,
                    start=code_start,
                    end=code_end,
                    placeholder=PII_PLACEHOLDERS[PIICategory.OTP_PIN],
                    detector_layer="L1_REGEX_CHECKSUM",
                )
            )

        for match in _OTP_REVERSE_RE.finditer(text):
            code_start, code_end = match.span("code")
            code_digits = re.sub(r"\D", "", match.group("code"))
            if not (4 <= len(code_digits) <= 8):
                continue
            spans.append(
                PIIDetectionSpan(
                    category=PIICategory.OTP_PIN,
                    start=code_start,
                    end=code_end,
                    placeholder=PII_PLACEHOLDERS[PIICategory.OTP_PIN],
                    detector_layer="L1_REGEX_CHECKSUM",
                )
            )

        return spans

    # --------------------------------------------------------------------------
    # Layer 2: Context-Aware NER (Optional Presidio) & Obfuscation Pass
    # --------------------------------------------------------------------------
    def _scan_layer2_contextual(self, text: str) -> list[PIIDetectionSpan]:
        spans: list[PIIDetectionSpan] = []

        # Obfuscated Email ("name [at] gmail [dot] com")
        for match in _OBFUSCATED_EMAIL_RE.finditer(text):
            spans.append(
                PIIDetectionSpan(
                    category=PIICategory.EMAIL,
                    start=match.start(),
                    end=match.end(),
                    placeholder=PII_PLACEHOLDERS[PIICategory.EMAIL],
                    detector_layer="L2_CONTEXTUAL_NER",
                )
            )

        # UPI VPA Handle ("rahul@okhdfcbank", "user@ybl")
        for match in _OBFUSCATED_UPI_VPA_RE.finditer(text):
            spans.append(
                PIIDetectionSpan(
                    category=PIICategory.CONTEXTUAL_PII,
                    start=match.start(),
                    end=match.end(),
                    placeholder=PII_PLACEHOLDERS[PIICategory.CONTEXTUAL_PII],
                    detector_layer="L2_CONTEXTUAL_NER",
                )
            )

        # Spelled-out number words for OTP / Aadhaar / Phone / Account (e.g. "my otp is four eight two nine")
        for match in _WORD_DIGIT_SEQ_RE.finditer(text):
            start, end = match.start(), match.end()
            words = re.findall(r"[A-Za-z]+", match.group(0).lower())
            digit_str = "".join(_NUMBER_WORDS[w] for w in words if w in _NUMBER_WORDS)
            context = text[max(0, start - 50) : min(len(text), end + 50)]
            if len(digit_str) == 12 and digit_str[0] not in ("0", "1"):
                spans.append(
                    PIIDetectionSpan(
                        category=PIICategory.AADHAAR,
                        start=start,
                        end=end,
                        placeholder=PII_PLACEHOLDERS[PIICategory.AADHAAR],
                        detector_layer="L2_CONTEXTUAL_NER",
                        verhoeff_valid=verify_verhoeff(digit_str),
                    )
                )
            elif len(digit_str) == 10 and digit_str[0] in "6789":
                spans.append(
                    PIIDetectionSpan(
                        category=PIICategory.PHONE,
                        start=start,
                        end=end,
                        placeholder=PII_PLACEHOLDERS[PIICategory.PHONE],
                        detector_layer="L2_CONTEXTUAL_NER",
                    )
                )
            elif 9 <= len(digit_str) <= 18 and _ACCOUNT_KEYWORDS_RE.search(context):
                spans.append(
                    PIIDetectionSpan(
                        category=PIICategory.BANK_ACCOUNT,
                        start=start,
                        end=end,
                        placeholder=PII_PLACEHOLDERS[PIICategory.BANK_ACCOUNT],
                        detector_layer="L2_CONTEXTUAL_NER",
                    )
                )
            elif 4 <= len(digit_str) <= 8 and re.search(
                r"\b(?:otp|mpin|tpin|pin|passcode|verification\s*code)\b",
                context,
                re.IGNORECASE,
            ):
                spans.append(
                    PIIDetectionSpan(
                        category=PIICategory.OTP_PIN,
                        start=start,
                        end=end,
                        placeholder=PII_PLACEHOLDERS[PIICategory.OTP_PIN],
                        detector_layer="L2_CONTEXTUAL_NER",
                    )
                )

        # Optional Microsoft Presidio Analyzer pass (restricted strictly to identifier entities
        # so AMC names like "Parag Parikh" or "Aditya Birla" are never misclassified as PERSON PII)
        if self._presidio_analyzer is not None:
            presidio_entity_map: dict[str, PIICategory] = {
                "IN_PAN": PIICategory.PAN,
                "IN_AADHAAR": PIICategory.AADHAAR,
                "PHONE_NUMBER": PIICategory.PHONE,
                "EMAIL_ADDRESS": PIICategory.EMAIL,
                "IBAN_CODE": PIICategory.BANK_ACCOUNT,
                "CREDIT_CARD": PIICategory.BANK_ACCOUNT,
                "US_BANK_NUMBER": PIICategory.BANK_ACCOUNT,
            }
            try:
                results = self._presidio_analyzer.analyze(
                    text=text,
                    entities=list(presidio_entity_map.keys()),
                    language="en",
                    score_threshold=0.65,
                )
                for res in results:
                    mapped_cat = presidio_entity_map.get(res.entity_type, PIICategory.CONTEXTUAL_PII)
                    if mapped_cat == PIICategory.EMAIL:
                        candidate = text[res.start : res.end].lower().strip()
                        if candidate in self._allowed_emails:
                            continue
                    spans.append(
                        PIIDetectionSpan(
                            category=mapped_cat,
                            start=res.start,
                            end=res.end,
                            placeholder=PII_PLACEHOLDERS[mapped_cat],
                            detector_layer="L2_CONTEXTUAL_NER",
                        )
                    )
            except Exception:
                # Layer 1 deterministic protections remain strictly active even if NER errors
                pass

        return spans

    @staticmethod
    def _resolve_overlaps(spans: list[PIIDetectionSpan]) -> list[PIIDetectionSpan]:
        if not spans:
            return []

        # Sort by longer span first, higher category priority second, earlier start third
        ranked = sorted(
            spans,
            key=lambda s: (-(s.end - s.start), -_CATEGORY_PRIORITY.get(s.category, 0), s.start),
        )
        accepted: list[PIIDetectionSpan] = []
        for candidate in ranked:
            overlaps = any(
                not (candidate.end <= existing.start or candidate.start >= existing.end)
                for existing in accepted
            )
            if not overlaps:
                accepted.append(candidate)

        return sorted(accepted, key=lambda s: s.start)

    @staticmethod
    def _apply_replacements(text: str, ordered_spans: list[PIIDetectionSpan]) -> str:
        chunks: list[str] = []
        cursor = 0
        for sp in ordered_spans:
            chunks.append(text[cursor : sp.start])
            chunks.append(sp.placeholder)
            cursor = sp.end
        chunks.append(text[cursor:])
        return "".join(chunks)


@lru_cache(maxsize=1)
def get_default_pii_firewall() -> PIIFirewall:
    from app.config import get_settings

    settings = get_settings()
    return PIIFirewall(enable_presidio=settings.enable_presidio_ner)
