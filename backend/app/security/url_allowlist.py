from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Concatenate, Generic, Literal, ParamSpec, TypeVar
from urllib.parse import urlparse, urlunparse

from app.config import load_allowlist_manifest, load_corpus_manifest

GateType = Literal["ingestion", "output"]

P = ParamSpec("P")
R = TypeVar("R")


class _HybridInstanceOrClassMethod(Generic[P, R]):
    """Allows calling methods as `OfficialSourceValidator.validate_url(...)` OR on an instance."""

    def __init__(self, func: Callable[Concatenate[Any, P], R]) -> None:
        self._func = func

    def __get__(self, instance: Any, owner: type[Any]) -> Callable[P, R]:
        target = instance if instance is not None else get_default_url_validator()

        def _bound(*args: P.args, **kwargs: P.kwargs) -> R:
            return self._func(target, *args, **kwargs)

        return _bound


class UntrustedSourceError(ValueError):
    """Raised whenever a URL violates official domain allowlist or active corpus governance."""

    def __init__(
        self,
        message: str,
        *,
        url: str = "",
        host: str = "",
        reason: str = "untrusted_source",
        gate: str = "ingestion",
    ) -> None:
        super().__init__(message)
        self.url = url
        self.host = host
        self.reason = reason
        self.gate = gate


@dataclass(frozen=True, slots=True)
class ValidatedSourceURL:
    url: str
    normalized_url: str
    host: str
    authority_type: str
    gate: GateType
    verified_in_corpus: bool


def normalize_canonical_url(raw_url: str) -> str:
    """Normalizes URL scheme/host casing, strips fragments and redundant trailing slash."""
    cleaned = raw_url.strip()
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or ""
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((scheme, netloc, path, parsed.params, parsed.query, ""))


def extract_manifest_corpus_urls(corpus_manifest: dict[str, Any] | None = None) -> set[str]:
    """Extracts all canonicalized official URLs and live feeds registered in corpus_manifest.yaml."""
    corpus = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
    url_fields = ("url", "secondary_url", "exchange_url", "fallback_url")
    urls: set[str] = set()

    for section in ("mutual_funds", "stocks", "regulatory_docs", "platform_support_docs"):
        for item in corpus.get(section, []):
            for field in url_fields:
                val = item.get(field)
                if val:
                    urls.add(normalize_canonical_url(str(val)))

    for feed in corpus.get("live_feeds", {}).values():
        for field in url_fields:
            val = feed.get(field)
            if val:
                urls.add(normalize_canonical_url(str(val)))

    return urls


_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f\s]")


class OfficialSourceValidator:
    """
    Deterministic code-level domain and URL allowlist validator
    (detailed-architecture.md Section 3.2).
    """

    def __init__(
        self,
        *,
        allowlist_manifest: dict[str, Any] | None = None,
        corpus_manifest: dict[str, Any] | None = None,
    ) -> None:
        manifest = allowlist_manifest if allowlist_manifest is not None else load_allowlist_manifest()
        policy = manifest.get("policy", {})
        self._require_https: bool = bool(policy.get("require_https", True))
        self._verify_corpus_on_output: bool = bool(
            policy.get("verify_against_active_corpus_on_output", True)
        )
        self._reject_unregistered_subdomains: bool = bool(
            policy.get("reject_unregistered_subdomains", True)
        )

        self._host_to_authority: dict[str, str] = {}
        for group in manifest.get("allowed_domains", {}).values():
            authority = str(group.get("authority_type", "OFFICIAL")).upper().strip()
            for host in group.get("hosts", []):
                normalized_host = str(host).lower().strip().rstrip(".")
                if normalized_host:
                    self._host_to_authority[normalized_host] = authority

        excluded = manifest.get("explicitly_excluded_domains", {})
        self._excluded_forums: set[str] = {
            str(h).lower().strip().rstrip(".")
            for h in excluded.get("community_forums", {}).get("blocked_hosts", [])
        }
        self._excluded_blogs: set[str] = {
            str(h).lower().strip().rstrip(".")
            for h in excluded.get("third_party_blogs_and_aggregators", {}).get("blocked_hosts", [])
        }
        self._manifest_corpus_urls: set[str] = extract_manifest_corpus_urls(corpus_manifest)

    @property
    def allowed_hosts(self) -> frozenset[str]:
        return frozenset(self._host_to_authority.keys())

    @property
    def manifest_corpus_urls(self) -> frozenset[str]:
        return frozenset(self._manifest_corpus_urls)

    @_HybridInstanceOrClassMethod
    def validate_url(
        self,
        url: str,
        *,
        gate: GateType = "ingestion",
        active_corpus_urls: set[str] | frozenset[str] | None = None,
        require_corpus_match: bool | None = None,
    ) -> ValidatedSourceURL:
        """
        Validates a URL against `config/allowlist_domains.yaml`.
          - At `gate="ingestion"`: enforces HTTPS, malformed/userinfo safety, and strict host allowlist.
          - At `gate="output"`: additionally verifies exact URL membership against `active_corpus_urls`
            (or `corpus_manifest.yaml` URLs) so hallucinated paths on allowlisted hosts are blocked.
        """
        if not isinstance(url, str) or not url.strip():
            raise UntrustedSourceError(
                "Empty or non-string URL rejected.",
                url=str(url),
                reason="empty_url",
                gate=gate,
            )

        cleaned = url.strip()
        if _CONTROL_CHAR_RE.search(cleaned):
            raise UntrustedSourceError(
                f"Malformed URL containing whitespace or control characters: {cleaned!r}",
                url=cleaned,
                reason="malformed_url",
                gate=gate,
            )

        parsed = urlparse(cleaned)
        scheme = (parsed.scheme or "").lower()

        if self._require_https and scheme != "https":
            raise UntrustedSourceError(
                f"Non-HTTPS URL rejected ({scheme or 'missing scheme'}): {cleaned}",
                url=cleaned,
                host=(parsed.hostname or "").lower(),
                reason="non_https_scheme",
                gate=gate,
            )
        if not self._require_https and scheme not in ("http", "https"):
            raise UntrustedSourceError(
                f"Unsupported URL scheme '{scheme}': {cleaned}",
                url=cleaned,
                reason="invalid_scheme",
                gate=gate,
            )

        if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
            raise UntrustedSourceError(
                "URLs with embedded userinfo credentials are prohibited.",
                url=cleaned,
                host=(parsed.hostname or "").lower(),
                reason="userinfo_prohibited",
                gate=gate,
            )

        try:
            port = parsed.port
        except ValueError as exc:
            raise UntrustedSourceError(
                f"Invalid port in URL: {cleaned}",
                url=cleaned,
                reason="invalid_port",
                gate=gate,
            ) from exc

        if port not in (None, 443):
            raise UntrustedSourceError(
                f"Non-standard port '{port}' rejected for official source URL: {cleaned}",
                url=cleaned,
                host=(parsed.hostname or "").lower(),
                reason="non_standard_port",
                gate=gate,
            )

        host = (parsed.hostname or "").lower().strip().rstrip(".")
        if not host:
            raise UntrustedSourceError(
                f"Missing hostname in URL: {cleaned}",
                url=cleaned,
                reason="missing_host",
                gate=gate,
            )

        # Block raw IPv4 / IPv6 literals
        try:
            ipaddress.ip_address(host)
            is_ip = True
        except ValueError:
            is_ip = False
        if is_ip:
            raise UntrustedSourceError(
                f"Raw IP literal '{host}' rejected; official domain hostname required.",
                url=cleaned,
                host=host,
                reason="ip_literal_prohibited",
                gate=gate,
            )

        # Explicit check for documented excluded community forums & third-party blogs/aggregators
        if self._matches_host_set(host, self._excluded_forums):
            raise UntrustedSourceError(
                f"Excluded community forum domain '{host}' rejected per Official Sources Only rule.",
                url=cleaned,
                host=host,
                reason="excluded_community_forum",
                gate=gate,
            )

        if self._matches_host_set(host, self._excluded_blogs):
            raise UntrustedSourceError(
                f"Excluded third-party blog/aggregator domain '{host}' rejected per Official Sources Only rule.",
                url=cleaned,
                host=host,
                reason="excluded_third_party_blog_or_aggregator",
                gate=gate,
            )

        # Exact host allowlist enforcement
        if host not in self._host_to_authority:
            if self._reject_unregistered_subdomains and any(
                host.endswith(f".{allowed}") for allowed in self._host_to_authority
            ):
                raise UntrustedSourceError(
                    f"Unregistered subdomain '{host}' rejected under STRICT_EXACT_HOST_ALLOWLIST.",
                    url=cleaned,
                    host=host,
                    reason="unregistered_subdomain",
                    gate=gate,
                )
            raise UntrustedSourceError(
                f"Untrusted domain '{host}' is not in config/allowlist_domains.yaml.",
                url=cleaned,
                host=host,
                reason="domain_not_allowlisted",
                gate=gate,
            )

        normalized = normalize_canonical_url(cleaned)
        authority = self._host_to_authority[host]

        should_check_corpus = (
            require_corpus_match
            if require_corpus_match is not None
            else (gate == "output" and self._verify_corpus_on_output)
        )
        verified_in_corpus = False

        if should_check_corpus:
            reference_pool = (
                {normalize_canonical_url(u) for u in active_corpus_urls}
                if active_corpus_urls is not None
                else self._manifest_corpus_urls
            )
            if normalized not in reference_pool:
                raise UntrustedSourceError(
                    f"Citation URL '{cleaned}' belongs to allowlisted host '{host}' "
                    "but is not registered in the active official corpus.",
                    url=cleaned,
                    host=host,
                    reason="url_not_in_active_corpus",
                    gate=gate,
                )
            verified_in_corpus = True
        else:
            verified_in_corpus = normalized in self._manifest_corpus_urls

        return ValidatedSourceURL(
            url=cleaned,
            normalized_url=normalized,
            host=host,
            authority_type=authority,
            gate=gate,
            verified_in_corpus=verified_in_corpus,
        )

    @_HybridInstanceOrClassMethod
    def validate_ingestion_url(self, url: str) -> ValidatedSourceURL:
        return self.validate_url(url, gate="ingestion", require_corpus_match=False)

    @_HybridInstanceOrClassMethod
    def validate_citation_url(
        self,
        url: str,
        *,
        active_corpus_urls: set[str] | frozenset[str] | None = None,
    ) -> ValidatedSourceURL:
        return self.validate_url(
            url,
            gate="output",
            active_corpus_urls=active_corpus_urls,
            require_corpus_match=True,
        )

    @_HybridInstanceOrClassMethod
    def is_allowed(self, url: str, *, gate: GateType = "ingestion") -> bool:
        try:
            self.validate_url(url, gate=gate)
            return True
        except UntrustedSourceError:
            return False

    @staticmethod
    def _matches_host_set(host: str, blocked_set: set[str]) -> bool:
        if host in blocked_set:
            return True
        return any(host.endswith(f".{blocked}") for blocked in blocked_set)


@lru_cache(maxsize=1)
def get_default_url_validator() -> OfficialSourceValidator:
    return OfficialSourceValidator()
