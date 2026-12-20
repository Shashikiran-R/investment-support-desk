from __future__ import annotations

import hashlib
import logging
import math
import re
from dataclasses import dataclass
from typing import Sequence

import httpx

from app.db.models import EMBEDDING_DIMENSIONS
from app.llm.model_router import LLMCallTelemetry, ModelRouter, ModelRouterError
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall

logger = logging.getLogger("isd.rag.embeddings")

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\+[0-9]+)?")

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "give",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "please",
        "show",
        "tell",
        "that",
        "the",
        "their",
        "this",
        "to",
        "under",
        "what",
        "when",
        "where",
        "which",
        "why",
        "with",
    }
)

# Domain synonym canonicalization boosts semantic alignment for deterministic local fallback embeddings
_FINANCIAL_SYNONYM_EXPANSIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bter\b", re.IGNORECASE), "total expense ratio fee"),
    (re.compile(r"\bexpense\s+ratio\b", re.IGNORECASE), "ter total expense ratio fee"),
    (re.compile(r"\bexit\s+load\b", re.IGNORECASE), "exit load redemption penalty slab"),
    (re.compile(r"\bredemption\s+penalty\b", re.IGNORECASE), "exit load redemption penalty"),
    (re.compile(r"\btax\s*saver\b", re.IGNORECASE), "elss lock in 3 years 80c"),
    (re.compile(r"\belss\b", re.IGNORECASE), "elss tax saver lock in 3 years 80c"),
    (re.compile(r"\bautopay\b", re.IGNORECASE), "upi mandate autopay sip payment"),
    (re.compile(r"\bupi\s+mandate\b", re.IGNORECASE), "upi mandate autopay sip payment"),
    (re.compile(r"\bre[\s-]?kyc\b", re.IGNORECASE), "kyc verification rekyc ckyc kra"),
    (re.compile(r"\bkyc\b", re.IGNORECASE), "kyc verification ckyc kra"),
    (re.compile(r"\bcut[\s-]?off\b", re.IGNORECASE), "nav cut off timing afternoon deadline allotment"),
    (re.compile(r"\bstamp\s+duty\b", re.IGNORECASE), "stamp duty 0.005 percent purchase"),
    (re.compile(r"\bdp\s+charges?\b", re.IGNORECASE), "dp depository participant cdsl sell charges"),
    (re.compile(r"\btop\s+100\b", re.IGNORECASE), "hdfc large cap top 100"),
)


@dataclass(frozen=True, slots=True)
class BatchEmbeddingResult:
    embeddings: list[list[float]]
    dimensions: int
    backend: str  # "model_router" | "deterministic_hash_768"
    telemetry: LLMCallTelemetry | None = None


def _hash_feature(feature: str, dimensions: int = EMBEDDING_DIMENSIONS) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    raw = int.from_bytes(digest, "little")
    bucket = raw % dimensions
    sign = 1.0 if ((raw >> 63) & 1) == 0 else -1.0
    return bucket, sign


def compute_deterministic_embedding(
    text: str,
    *,
    dimensions: int = EMBEDDING_DIMENSIONS,
) -> list[float]:
    """
    Deterministic L2-normalized 768-d semantic feature hashing vector used as a zero-key
    offline fallback when neither cloud embedding API keys nor local Ollama are reachable.
    """
    normalized = text.lower().strip()
    for pattern, expansion in _FINANCIAL_SYNONYM_EXPANSIONS:
        if pattern.search(normalized):
            normalized = f"{normalized} {expansion}"

    raw_tokens = _TOKEN_RE.findall(normalized)
    tokens = [t for t in raw_tokens if t not in _STOPWORDS and len(t) > 1]
    if not tokens:
        tokens = raw_tokens or ["empty"]

    vec = [0.0] * dimensions

    # 1. Weighted content unigrams (TF-sublinear scaling)
    tf_counts: dict[str, int] = {}
    for tok in tokens:
        tf_counts[tok] = tf_counts.get(tok, 0) + 1

    for tok, count in tf_counts.items():
        weight = 2.4 * (1.0 + math.log(count))
        # Multi-probe into 2 independent buckets to minimize hash collision variance in 768-d
        b1, s1 = _hash_feature(f"u1:{tok}", dimensions)
        b2, s2 = _hash_feature(f"u2:{tok}", dimensions)
        vec[b1] += s1 * weight
        vec[b2] += s2 * (weight * 0.75)

        # Character 4-grams for morphological & ticker/slug alignment
        if len(tok) >= 4:
            padded = f"<{tok}>"
            for i in range(len(padded) - 3):
                cgram = padded[i : i + 4]
                bc, sc = _hash_feature(f"c4:{cgram}", dimensions)
                vec[bc] += sc * 0.35

    # 2. Ordered content bigrams for phrase precision (e.g., "exit load", "hdfc mid")
    for idx in range(len(tokens) - 1):
        bigram = f"{tokens[idx]}_{tokens[idx + 1]}"
        bb, sb = _hash_feature(f"bg:{bigram}", dimensions)
        vec[bb] += sb * 1.8

    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        vec[0] = 1.0
        return vec
    return [round(v / norm, 7) for v in vec]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Computes cosine similarity in [-1.0, 1.0] between two equal-dimension vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b, strict=True):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    if denom <= 1e-12:
        return 0.0
    return dot / denom


async def embed_texts_resilient(
    texts: list[str],
    *,
    model_router: ModelRouter | None = None,
    pii_firewall: PIIFirewall | None = None,
    allow_deterministic_fallback: bool = True,
) -> BatchEmbeddingResult:
    """
    Generates 768-d embeddings via `ModelRouter.embed` first, enforcing strict Zero-PII checks,
    and gracefully falling back to deterministic 768-d semantic hashing if remote/Ollama
    providers are unconfigured or unreachable.
    """
    fw = pii_firewall or get_default_pii_firewall()
    for idx, txt in enumerate(texts):
        scan = fw.scan(txt)
        if scan.contains_pii:
            raise PIILeakageException(
                boundary="rag_embeddings",
                field_name=f"texts[{idx}]",
                categories=scan.detected_categories,
            )

    if not texts:
        return BatchEmbeddingResult(
            embeddings=[],
            dimensions=EMBEDDING_DIMENSIONS,
            backend="model_router" if model_router is not None else "deterministic_hash_768",
        )

    if model_router is not None:
        try:
            resp = await model_router.embed(texts)
            return BatchEmbeddingResult(
                embeddings=resp.embeddings,
                dimensions=resp.dimensions,
                backend="model_router",
                telemetry=resp.telemetry,
            )
        except PIILeakageException:
            raise
        except (ModelRouterError, httpx.HTTPError, OSError) as exc:
            if not allow_deterministic_fallback:
                raise
            logger.info(
                "ModelRouter embedding provider unavailable (%s); using deterministic 768-d vector fallback for %d text(s).",
                exc.__class__.__name__,
                len(texts),
            )

    vectors = [compute_deterministic_embedding(t, dimensions=EMBEDDING_DIMENSIONS) for t in texts]
    return BatchEmbeddingResult(
        embeddings=vectors,
        dimensions=EMBEDDING_DIMENSIONS,
        backend="deterministic_hash_768",
        telemetry=None,
    )
