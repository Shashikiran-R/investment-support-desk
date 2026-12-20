from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass, field
from datetime import date
import hashlib
from html.parser import HTMLParser
import json
import logging
import re
from typing import Any
import uuid

import httpx
from sqlalchemy import delete, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import (
    Settings,
    get_settings,
    load_corpus_manifest,
    load_model_routing_manifest,
)
from app.db.models import DocumentChunk, Source
from app.db.session import get_async_session_factory
from app.llm.model_router import ModelRouter
from app.loops.base import CorpusRefreshedEvent
from app.rag.corpus_reference import (
    MUTUAL_FUND_FACTS,
    REGULATORY_AND_SUPPORT_DOCS,
    STOCK_EXTRA_FACTS,
)
from app.rag.embeddings import embed_texts_resilient
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import (
    OfficialSourceValidator,
    get_default_url_validator,
)

logger = logging.getLogger("isd.rag.ingestion")

_SOURCE_UUID_NAMESPACE = uuid.UUID("7b8c9a12-4e55-4b10-9c31-18d2e99f2a01")
_TOKEN_APPROX_RE = re.compile(r"[A-Za-z0-9]+|[%₹|:/.,+-]")
_WHITESPACE_RE = re.compile(r"[ \t]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")

# Regex helpers for extracting structured facts from raw HTML/PDF prose when live pages respond
_TER_EXTRACT_RE = re.compile(
    r"(?:expense\s+ratio|total\s+expense\s+ratio|\bTER\b)[^0-9%]{0,40}(\d{1,2}\.\d{1,2}\s*%)",
    re.IGNORECASE,
)
_ISIN_EXTRACT_RE = re.compile(r"\b(IN[EF][A-Z0-9]{9})\b")
_MIN_SIP_EXTRACT_RE = re.compile(
    r"(?:min(?:imum)?\s+sip)[^0-9]{0,25}(?:rs\.?|inr|₹)?\s*([0-9,]{2,6})",
    re.IGNORECASE,
)


def deterministic_source_uuid(url: str) -> uuid.UUID:
    """Produces a deterministic UUIDv5 for each canonical official URL."""
    return uuid.uuid5(_SOURCE_UUID_NAMESPACE, url.strip())


def estimate_token_count(text: str) -> int:
    """
    Fast deterministic BPE token estimator calibrated to financial prose & Markdown tables
    (words + numeric/punctuation pieces ~ 1.0x fine-grained regex tokens).
    """
    if not text:
        return 0
    return len(_TOKEN_APPROX_RE.findall(text))


@dataclass(slots=True)
class NormalizedDocument:
    source_uuid: uuid.UUID
    manifest_source_id: str
    url: str
    secondary_urls: list[str]
    title: str
    authority_type: str
    asset_type: str
    entity_slug: str
    default_fact_category: str
    markdown_body: str
    structured_facts: dict[str, Any]
    content_sha256: str
    last_checked_at: date
    fetched_live_html: bool = False


@dataclass(slots=True)
class ChunkPayload:
    chunk_index: int
    chunk_text: str
    fact_category: str
    token_count: int
    contains_table: bool
    metadata_json: dict[str, Any]


@dataclass(slots=True)
class CorpusSyncSummary:
    total_manifest_sources: int
    inserted_sources: int = 0
    updated_sources: int = 0
    unchanged_sources: int = 0
    total_chunks_written: int = 0
    live_html_enriched_count: int = 0
    embedding_backend: str = "deterministic_hash_768"
    last_checked_at: str = ""
    failed_urls: list[str] = field(default_factory=list)
    updated_source_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _CleanHTMLToMarkdownParser(HTMLParser):
    """
    Lightweight stdlib HTML -> Markdown + atomic pipe-table extractor.
    Strips scripts, styles, navigation Chrome, footers, and forms.
    """

    _IGNORED_TAGS: frozenset[str] = frozenset(
        {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form", "iframe", "button"}
    )
    _HEADING_TAGS: frozenset[str] = frozenset({"h1", "h2", "h3", "h4"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignore_depth = 0
        self._in_table = False
        self._current_table_rows: list[list[str]] = []
        self._current_row: list[str] | None = None
        self._current_cell_parts: list[str] | None = None
        self._blocks: list[str] = []
        self._current_text_parts: list[str] = []
        self._active_heading: str | None = None
        self._in_li = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._IGNORED_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth > 0:
            return

        if t == "table":
            self._flush_text_block()
            self._in_table = True
            self._current_table_rows = []
        elif t == "tr" and self._in_table:
            self._current_row = []
        elif t in ("td", "th") and self._in_table and self._current_row is not None:
            self._current_cell_parts = []
        elif t in self._HEADING_TAGS:
            self._flush_text_block()
            self._active_heading = t
        elif t == "li":
            self._flush_text_block()
            self._in_li = True
        elif t in ("p", "div", "section", "article", "br"):
            if t == "br":
                self._current_text_parts.append(" ")
            else:
                self._flush_text_block()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._IGNORED_TAGS:
            self._ignore_depth = max(0, self._ignore_depth - 1)
            return
        if self._ignore_depth > 0:
            return

        if t in ("td", "th") and self._in_table and self._current_row is not None and self._current_cell_parts is not None:
            cell = _WHITESPACE_RE.sub(" ", "".join(self._current_cell_parts)).strip().replace("|", "/")
            self._current_row.append(cell)
            self._current_cell_parts = None
        elif t == "tr" and self._in_table and self._current_row is not None:
            if any(c for c in self._current_row):
                self._current_table_rows.append(self._current_row)
            self._current_row = None
        elif t == "table" and self._in_table:
            md_table = self._render_markdown_table(self._current_table_rows)
            if md_table:
                self._blocks.append(md_table)
            self._in_table = False
            self._current_table_rows = []
        elif t in self._HEADING_TAGS:
            self._flush_text_block()
            self._active_heading = None
        elif t == "li":
            self._flush_text_block()
            self._in_li = False
        elif t in ("p", "div", "section", "article"):
            self._flush_text_block()

    def handle_data(self, data: str) -> None:
        if self._ignore_depth > 0:
            return
        if self._in_table and self._current_cell_parts is not None:
            self._current_cell_parts.append(data)
        else:
            self._current_text_parts.append(data)

    def _flush_text_block(self) -> None:
        if not self._current_text_parts:
            return
        cleaned = _WHITESPACE_RE.sub(" ", "".join(self._current_text_parts)).strip()
        self._current_text_parts = []
        if len(cleaned) < 3:
            return
        if self._active_heading:
            self._blocks.append(f"### {cleaned}")
        elif self._in_li:
            self._blocks.append(f"- {cleaned}")
        else:
            self._blocks.append(cleaned)

    @staticmethod
    def _render_markdown_table(rows: list[list[str]]) -> str:
        if len(rows) < 2:
            return ""
        col_count = max(len(r) for r in rows)
        if col_count < 2 or col_count > 10:
            return ""
        padded = [r + [""] * (col_count - len(r)) for r in rows[:25]]
        header = "| " + " | ".join(padded[0]) + " |"
        divider = "| " + " | ".join(["---"] * col_count) + " |"
        body_lines = ["| " + " | ".join(r) + " |" for r in padded[1:]]
        return "\n".join([header, divider, *body_lines])

    def to_markdown(self) -> str:
        self._flush_text_block()
        deduped: list[str] = []
        seen: set[str] = set()
        for blk in self._blocks:
            key = blk.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(blk)
        joined = "\n\n".join(deduped)
        return _BLANK_LINES_RE.sub("\n\n", joined).strip()


def extract_markdown_and_facts_from_raw_bytes(
    raw_bytes: bytes,
    content_type: str = "text/html",
    *,
    pii_firewall: PIIFirewall | None = None,
) -> tuple[str, dict[str, Any]]:
    """
    Normalizes raw HTML or PDF payload bytes into Zero-PII clean Markdown + extracted structured hints.
    """
    fw = pii_firewall or get_default_pii_firewall()

    if raw_bytes.startswith(b"%PDF") or "application/pdf" in content_type.lower():
        # Lightweight printable ASCII/UTF-8 text stream fallback for PDF bytes
        decoded = raw_bytes.decode("latin-1", errors="ignore")
        text_runs = re.findall(r"\(([^\(\)\\]{4,200})\)", decoded)
        extracted_md = " ".join(text_runs)
    else:
        html_str = raw_bytes.decode("utf-8", errors="replace")
        parser = _CleanHTMLToMarkdownParser()
        parser.feed(html_str)
        extracted_md = parser.to_markdown()

    # Scrub any incidental helpline numbers / contact emails present on public web pages
    scrubbed_md, _, _ = fw.scrub_inline(extracted_md)

    extracted_hints: dict[str, Any] = {}
    ter_match = _TER_EXTRACT_RE.search(scrubbed_md)
    if ter_match:
        extracted_hints["detected_ter"] = ter_match.group(1).replace(" ", "")
    isin_match = _ISIN_EXTRACT_RE.search(scrubbed_md)
    if isin_match:
        extracted_hints["detected_isin"] = isin_match.group(1)
    sip_match = _MIN_SIP_EXTRACT_RE.search(scrubbed_md)
    if sip_match:
        try:
            extracted_hints["detected_min_sip_inr"] = int(sip_match.group(1).replace(",", ""))
        except ValueError:
            pass

    return scrubbed_md, extracted_hints


def _infer_chunk_fact_category(text: str, asset_type: str, default_category: str) -> str:
    lower = text.lower()
    if "exit load" in lower and ("expense ratio" in lower or "total expense ratio" in lower):
        if lower.count("exit load") > lower.count("expense ratio"):
            return "exit_load"
        return "expense_ratio"
    if "graded exit load" in lower or "exit load slab" in lower or "exit load schedule" in lower:
        return "exit_load"
    if "total expense ratio" in lower or "ter slab" in lower or "brokerage" in lower or "dp charge" in lower:
        return "expense_ratio"
    if "minimum sip" in lower or "lock-in" in lower or "section 80c" in lower:
        return "min_sip"
    if "re-kyc" in lower or "kyc verification" in lower or "ckyc" in lower or "kra status" in lower:
        return "kyc"
    if "autopay" in lower or "upi mandate" in lower or "order in progress" in lower:
        return "payments"
    if "capital gains" in lower or "consolidated account statement" in lower:
        return "statements"
    if "redemption" in lower or "t+1 rolling settlement" in lower or "cut-off" in lower:
        return "redemption"
    if "account opening" in lower or "video kyc" in lower:
        return "onboarding"
    if "investor charter" in lower or "riskometer" in lower:
        return "investor_education"
    if asset_type == "STOCK":
        return "company_profile"
    return default_category


class TableAwareSemanticChunker:
    """
    Table-aware semantic chunker implementing the locked Phase 0 production defaults
    (config/model_routing.yaml & research.md Section 5):
      - Target 350–500 token window (`target_chunk_tokens = 400`)
      - 60-token sliding overlap across multi-chunk prose blocks
      - 100% atomic preservation of Markdown pipe tables (`| ... |`)
      - Pre-pended entity + section header on every chunk
    """

    def __init__(
        self,
        *,
        target_tokens: int = 400,
        min_tokens: int = 350,
        max_tokens: int = 500,
        overlap_tokens: int = 60,
        preserve_atomic_tables: bool = True,
        prepend_entity_header: bool = True,
    ) -> None:
        self.target_tokens = target_tokens
        self.min_tokens = min_tokens
        self.max_tokens = max_tokens
        self.overlap_tokens = overlap_tokens
        self.preserve_atomic_tables = preserve_atomic_tables
        self.prepend_entity_header = prepend_entity_header

    @classmethod
    def from_routing_manifest(cls, manifest: dict[str, Any] | None = None) -> TableAwareSemanticChunker:
        cfg = (manifest or load_model_routing_manifest()).get("chunking_defaults", {})
        return cls(
            target_tokens=int(cfg.get("target_chunk_tokens", 400)),
            min_tokens=int(cfg.get("min_chunk_tokens", 350)),
            max_tokens=int(cfg.get("max_chunk_tokens", 500)),
            overlap_tokens=int(cfg.get("chunk_overlap_tokens", 60)),
            preserve_atomic_tables=bool(cfg.get("preserve_atomic_tables", True)),
            prepend_entity_header=bool(cfg.get("prepend_entity_section_header", True)),
        )

    def chunk_document(self, doc: NormalizedDocument) -> list[ChunkPayload]:
        blocks = self._parse_blocks(doc.markdown_body)
        if not blocks:
            return []

        header_prefix_base = self._build_entity_prefix(doc)
        packed_units: list[tuple[str, str, bool]] = []  # (section_title, body_text, has_table)

        current_section = "Overview"
        current_parts: list[str] = []
        current_tokens = 0
        current_has_table = False

        header_overhead = estimate_token_count(f"{header_prefix_base} | Section: Overview & Fee Schedule\n\n") + 12
        effective_max = max(200, self.max_tokens - header_overhead)
        effective_min = max(150, self.min_tokens - header_overhead)

        def _flush_current(overlap_seed: list[str] | None = None) -> None:
            nonlocal current_parts, current_tokens, current_has_table
            if not current_parts:
                return
            joined = "\n\n".join(current_parts).strip()
            if joined:
                packed_units.append((current_section, joined, current_has_table))
            if overlap_seed:
                current_parts = list(overlap_seed)
                current_tokens = sum(estimate_token_count(p) for p in current_parts)
                current_has_table = any(self._is_markdown_table(p) for p in current_parts)
            else:
                current_parts = []
                current_tokens = 0
                current_has_table = False

        for section_title, block_text, is_table in blocks:
            block_tok = estimate_token_count(block_text)

            # Never split an atomic table across chunks
            if is_table and self.preserve_atomic_tables:
                if current_parts and (current_tokens + block_tok > effective_max):
                    _flush_current()
                if not current_parts:
                    current_section = section_title
                current_parts.append(block_text)
                current_tokens += block_tok
                current_has_table = True
                if current_tokens >= effective_min:
                    _flush_current()
                continue

            # Oversized single prose paragraph: split on sentence boundaries with 60-token overlap
            if block_tok > effective_max:
                if current_parts:
                    _flush_current()
                current_section = section_title
                for sub_text in self._split_long_prose_with_overlap(block_text, effective_max):
                    packed_units.append((section_title, sub_text, False))
                continue

            if current_parts and (current_tokens + block_tok > effective_max):
                overlap = self._tail_overlap_words(current_parts[-1]) if not current_has_table else []
                _flush_current(overlap_seed=overlap)
                current_section = section_title

            if not current_parts:
                current_section = section_title
            current_parts.append(block_text)
            current_tokens += block_tok

        _flush_current()

        # Merge trailing tiny runt chunk (< 120 tokens) into predecessor only if combined size fits max_tokens
        if len(packed_units) >= 2:
            last_sec, last_body, last_tbl = packed_units[-1]
            prev_sec, prev_body, prev_tbl = packed_units[-2]
            if (
                estimate_token_count(last_body) < 120
                and (estimate_token_count(prev_body) + estimate_token_count(last_body) + header_overhead)
                <= self.max_tokens
            ):
                merged_sec = prev_sec if prev_sec == last_sec else f"{prev_sec} & {last_sec}"
                packed_units[-2] = (merged_sec, f"{prev_body}\n\n{last_body}", prev_tbl or last_tbl)
                packed_units.pop()

        chunks: list[ChunkPayload] = []
        for idx, (sec_title, body, has_table) in enumerate(packed_units):
            if self.prepend_entity_header:
                full_text = f"{header_prefix_base} | Section: {sec_title}\n\n{body}"
            else:
                full_text = body

            tok_count = estimate_token_count(full_text)
            fact_cat = _infer_chunk_fact_category(body, doc.asset_type, doc.default_fact_category)
            metadata = {
                "source_id": str(doc.source_uuid),
                "manifest_source_id": doc.manifest_source_id,
                "source_url": doc.url,
                "source_title": doc.title,
                "authority_type": doc.authority_type,
                "asset_type": doc.asset_type,
                "entity_slug": doc.entity_slug,
                "fact_category": fact_cat,
                "section_title": sec_title,
                "last_checked_at": doc.last_checked_at.isoformat(),
                "token_count": tok_count,
                "contains_table": has_table,
                "structured_facts": doc.structured_facts,
            }
            chunks.append(
                ChunkPayload(
                    chunk_index=idx,
                    chunk_text=full_text,
                    fact_category=fact_cat,
                    token_count=tok_count,
                    contains_table=has_table,
                    metadata_json=metadata,
                )
            )
        return chunks

    @staticmethod
    def _build_entity_prefix(doc: NormalizedDocument) -> str:
        label_map = {
            "MUTUAL_FUND": "Scheme",
            "STOCK": "Stock",
            "REGULATORY": "Regulatory Guide",
            "PLATFORM_SUPPORT": "Groww Official Help",
        }
        prefix_label = label_map.get(doc.asset_type, "Document")
        return f"{prefix_label}: {doc.title} (Slug: {doc.entity_slug} | Authority: {doc.authority_type})"

    @staticmethod
    def _is_markdown_table(paragraph: str) -> bool:
        lines = [ln.strip() for ln in paragraph.strip().splitlines() if ln.strip()]
        if len(lines) < 2:
            return False
        return lines[0].startswith("|") and lines[1].startswith("|") and "---" in lines[1]

    def _parse_blocks(self, markdown_text: str) -> list[tuple[str, str, bool]]:
        """Splits Markdown into (section_title, block_text, is_table) preserving pipe tables intact."""
        lines = markdown_text.splitlines()
        blocks: list[tuple[str, str, bool]] = []
        current_section = "Overview"
        buffer: list[str] = []
        in_table = False

        def _flush_buffer() -> None:
            nonlocal buffer, in_table
            if not buffer:
                return
            paragraph = "\n".join(buffer).strip()
            buffer = []
            if paragraph:
                blocks.append((current_section, paragraph, self._is_markdown_table(paragraph)))
            in_table = False

        for raw_line in lines:
            stripped = raw_line.strip()
            if stripped.startswith("#"):
                _flush_buffer()
                heading_text = stripped.lstrip("#").strip()
                if heading_text:
                    current_section = heading_text
                continue

            is_pipe_row = stripped.startswith("|") and stripped.endswith("|")
            if is_pipe_row:
                if not in_table and buffer:
                    _flush_buffer()
                in_table = True
                buffer.append(stripped)
                continue

            if in_table and not is_pipe_row:
                _flush_buffer()

            if not stripped:
                _flush_buffer()
            else:
                buffer.append(raw_line)

        _flush_buffer()
        return blocks

    def _tail_overlap_words(self, text: str) -> list[str]:
        if self.overlap_tokens <= 0:
            return []
        words = text.split()
        if len(words) <= self.overlap_tokens:
            return []
        tail = " ".join(words[-self.overlap_tokens :])
        return [f"(Context overlap) {tail}"]

    def _split_long_prose_with_overlap(self, text: str, max_tok: int) -> list[str]:
        words = text.split()
        if not words:
            return []
        step = max(60, max_tok - self.overlap_tokens)
        windows: list[str] = []
        pos = 0
        while pos < len(words):
            chunk_words = words[pos : pos + max_tok]
            windows.append(" ".join(chunk_words))
            if pos + max_tok >= len(words):
                break
            pos += step
        return windows


class MultiSourceETL:
    """
    Multi-Source Official Corpus ETL & Normalizer (detailed-architecture.md Section 4.1 & 4.2):
      - Strictly validates every URL in `config/corpus_manifest.yaml` through `OfficialSourceValidator`.
      - Transforms ~30 Mutual Funds (incl. 5 mandatory Milestone 1 HDFC URLs), ~30 NSE/BSE Stocks,
        7 AMFI/SEBI regulatory docs, and 7 Groww Help Center docs into normalized Markdown + JSON fact blocks.
      - Optionally enriches documents via live HTTP fetch (scrubbed via `PIIFirewall`), computing
        `content_sha256` to skip unchanged pages on re-runs.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        corpus_manifest: dict[str, Any] | None = None,
        url_validator: OfficialSourceValidator | None = None,
        pii_firewall: PIIFirewall | None = None,
        model_router: ModelRouter | None = None,
        chunker: TableAwareSemanticChunker | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._validator = url_validator or get_default_url_validator()
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._model_router = model_router or ModelRouter(
            settings=self._settings,
            pii_firewall=self._firewall,
        )
        self._chunker = chunker or TableAwareSemanticChunker.from_routing_manifest()
        self._http_transport = http_transport

    def build_manifest_documents(
        self,
        *,
        checked_date: date | None = None,
        live_html_cache: dict[str, tuple[str, dict[str, Any]]] | None = None,
    ) -> list[NormalizedDocument]:
        """Validates all manifest entries against allowlist and builds normalized documents."""
        as_of = checked_date or date.today()
        html_map = live_html_cache or {}
        docs: list[NormalizedDocument] = []

        for mf in self._manifest.get("mutual_funds", []):
            docs.append(self._normalize_mutual_fund(mf, as_of=as_of, html_map=html_map))

        for stk in self._manifest.get("stocks", []):
            docs.append(self._normalize_stock(stk, as_of=as_of, html_map=html_map))

        for reg in self._manifest.get("regulatory_docs", []):
            docs.append(self._normalize_regulatory_or_support(reg, as_of=as_of, html_map=html_map))

        for sup in self._manifest.get("platform_support_docs", []):
            docs.append(self._normalize_regulatory_or_support(sup, as_of=as_of, html_map=html_map))

        return docs

    async def fetch_live_pages(
        self,
        urls: list[str],
        *,
        timeout_sec: float = 3.5,
        concurrency: int = 12,
    ) -> tuple[dict[str, tuple[str, dict[str, Any]]], list[str]]:
        """
        Concurrently fetches allowlisted official HTML/PDF pages, returning normalized
        Zero-PII excerpts for pages that serve server-rendered factual content.
        """
        for u in urls:
            self._validator.validate_ingestion_url(u)

        sem = asyncio.Semaphore(concurrency)
        results: dict[str, tuple[str, dict[str, Any]]] = {}
        failed_urls: list[str] = []
        headers = {
            "User-Agent": "GrowwInvestmentSupportDesk-OfficialCorpusBot/1.0 (+https://groww.in)",
            "Accept": "text/html,application/pdf;q=0.9,*/*;q=0.5",
        }

        async with httpx.AsyncClient(
            timeout=timeout_sec,
            follow_redirects=True,
            headers=headers,
            transport=self._http_transport,
        ) as client:

            async def _fetch_one(target_url: str) -> None:
                async with sem:
                    try:
                        resp = await client.get(target_url)
                        # Re-validate final redirect destination against allowlist
                        self._validator.validate_ingestion_url(str(resp.url))
                        if resp.status_code == 200 and resp.content:
                            ctype = resp.headers.get("content-type", "text/html")
                            md, hints = extract_markdown_and_facts_from_raw_bytes(
                                resp.content,
                                ctype,
                                pii_firewall=self._firewall,
                            )
                            if estimate_token_count(md) >= 40:
                                results[target_url] = (md, hints)
                        else:
                            failed_urls.append(target_url)
                    except Exception:
                        failed_urls.append(target_url)

            await asyncio.gather(*[_fetch_one(u) for u in urls])

        return results, failed_urls

    def _validate_entry_urls(self, entry: dict[str, Any]) -> tuple[str, list[str]]:
        primary_raw = str(entry.get("url", "")).strip()
        validated_primary = self._validator.validate_ingestion_url(primary_raw)
        secondary: list[str] = []
        for field_name in ("secondary_url", "exchange_url", "fallback_url"):
            extra = entry.get(field_name)
            if extra:
                v_extra = self._validator.validate_ingestion_url(str(extra))
                secondary.append(v_extra.url)
        return validated_primary.url, secondary

    def _normalize_mutual_fund(
        self,
        entry: dict[str, Any],
        *,
        as_of: date,
        html_map: dict[str, tuple[str, dict[str, Any]]],
    ) -> NormalizedDocument:
        primary_url, secondary_urls = self._validate_entry_urls(entry)
        slug = str(entry["entity_slug"])
        title = str(entry["title"])
        amc_name = str(entry.get("amc_name", "Official AMC"))
        category = str(entry.get("category", "Equity"))
        amfi_code = str(entry.get("amfi_scheme_code", ""))
        aliases = [str(a) for a in entry.get("aliases", [])]
        ref = MUTUAL_FUND_FACTS.get(slug, {})

        live_tuple = html_map.get(primary_url)
        live_hints = live_tuple[1] if live_tuple else {}

        ter_direct = str(live_hints.get("detected_ter") or ref.get("expense_ratio_direct", "0.75%"))
        ter_regular = str(ref.get("expense_ratio_regular", "1.50%"))
        exit_load_summary = str(
            ref.get(
                "exit_load_summary",
                "1.00% if units are redeemed or switched out within 1 year of allotment; Nil after 1 year.",
            )
        )
        slabs = ref.get(
            "exit_load_slabs",
            [
                {"holding_period": "Within 1 year from allotment", "exit_load": "1.00%"},
                {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
            ],
        )
        min_sip = int(live_hints.get("detected_min_sip_inr") or ref.get("min_sip_inr", 500))
        min_lumpsum = int(ref.get("min_lumpsum_inr", 500))
        lock_in = str(ref.get("lock_in_period", "None (No lock-in period)"))
        benchmark = str(ref.get("benchmark_index", "NIFTY 500 Total Return Index (TRI)"))
        riskometer = str(ref.get("riskometer", "Very High"))
        settlement = str(ref.get("redemption_settlement", "T+2 working days"))
        cutoff = "1:30 PM IST (Purchase) / 3:00 PM IST (Redemption)" if "Liquid" in category else "3:00 PM IST"

        structured_facts: dict[str, Any] = {
            "entity_slug": slug,
            "scheme_title": title,
            "amc_name": amc_name,
            "category": category,
            "amfi_scheme_code": amfi_code,
            "plan_option": ref.get("plan_type", "Direct Plan - Growth Option"),
            "expense_ratio_direct": ter_direct,
            "expense_ratio_regular": ter_regular,
            "exit_load_summary": exit_load_summary,
            "exit_load_slabs": slabs,
            "min_sip_inr": min_sip,
            "min_lumpsum_inr": min_lumpsum,
            "lock_in_period": lock_in,
            "benchmark_index": benchmark,
            "riskometer": riskometer,
            "stamp_duty": "0.005% on purchases (lump sum & SIP)",
            "nav_cutoff_ist": cutoff,
            "redemption_settlement": settlement,
            "official_url": primary_url,
            "aliases": aliases,
        }

        slab_rows = "\n".join(
            f"| {row['holding_period']} | {row['exit_load']} |" for row in slabs
        )

        markdown_sections = [
            f"# {title}",
            "## Scheme Overview, Investment Minimums, Benchmark & Riskometer",
            (
                f"**{title}** (Entity Slug: `{slug}`, AMFI Scheme Code: `{amfi_code}`) is an open-ended **{category}** "
                f"mutual fund scheme managed by **{amc_name}** under the Direct Plan — Growth Option (zero distributor commission on Groww). "
                f"The scheme tracks the **{benchmark}** benchmark index and carries a SEBI Product Riskometer rating of **{riskometer}**. "
                f"The minimum Systematic Investment Plan (SIP) installment amount is **Rs. {min_sip}**, and the minimum lump sum investment "
                f"amount is **Rs. {min_lumpsum}**. The statutory lock-in period is **{lock_in}**. "
                f"Official recognized aliases include: {', '.join(aliases) if aliases else title}."
            ),
            (
                "| Scheme Attribute | Official Verified Specification |\n"
                "| --- | --- |\n"
                f"| Scheme Name | {title} |\n"
                f"| Asset Management Company (AMC) | {amc_name} |\n"
                f"| SEBI Category | {category} |\n"
                f"| AMFI Scheme Code | {amfi_code} |\n"
                f"| Benchmark Index | {benchmark} |\n"
                f"| SEBI Riskometer Rating | {riskometer} |\n"
                f"| Minimum SIP Amount | Rs. {min_sip} |\n"
                f"| Minimum Lump Sum Amount | Rs. {min_lumpsum} |\n"
                f"| Statutory Lock-In Period | {lock_in} |"
            ),
            "## Total Expense Ratio (TER), Exit Load Slabs & Settlement Rules",
            (
                f"The Direct Plan Total Expense Ratio (TER) of **{title}** is **{ter_direct}** per annum "
                f"(compared to `{ter_regular}` in the Regular Plan), accrued daily prior to AMFI NAV publication. "
                f"**Exit Load Rule:** {exit_load_summary} Exit load and holding windows are computed on a First-In, First-Out (FIFO) basis "
                f"from each unit allotment date. A statutory SEBI/AMFI stamp duty of **0.005%** applies on all purchases (SIP and lump sum), "
                f"with Nil stamp duty on redemptions. Applicable AMFI NAV cut-off timing is **{cutoff}**, and standard redemption proceeds "
                f"settle within **{settlement}**."
            ),
            (
                "| Holding Period / Redemption Window | Applicable Exit Load & Fee Rule |\n"
                "| --- | --- |\n"
                f"{slab_rows}\n"
                f"| Direct Plan Total Expense Ratio (TER) | {ter_direct} per annum |\n"
                f"| Statutory Purchase Stamp Duty | 0.005% of net purchase amount |"
            ),
        ]

        if live_tuple:
            # Append bounded scrubbed live excerpt (up to 700 chars) if live page yielded server prose
            live_excerpt = live_tuple[0][:700].strip()
            if live_excerpt:
                markdown_sections.extend(
                    [
                        "## Live Official Page Excerpt",
                        live_excerpt,
                    ]
                )

        markdown_body = "\n\n".join(markdown_sections)
        markdown_body, _, _ = self._firewall.scrub_inline(markdown_body)
        sha = self._compute_doc_hash(markdown_body, structured_facts)

        return NormalizedDocument(
            source_uuid=deterministic_source_uuid(primary_url),
            manifest_source_id=str(entry["source_id"]),
            url=primary_url,
            secondary_urls=secondary_urls,
            title=title,
            authority_type=str(entry["authority_type"]),
            asset_type="MUTUAL_FUND",
            entity_slug=slug,
            default_fact_category="expense_ratio",
            markdown_body=markdown_body,
            structured_facts=structured_facts,
            content_sha256=sha,
            last_checked_at=as_of,
            fetched_live_html=bool(live_tuple),
        )

    def _normalize_stock(
        self,
        entry: dict[str, Any],
        *,
        as_of: date,
        html_map: dict[str, tuple[str, dict[str, Any]]],
    ) -> NormalizedDocument:
        primary_url, secondary_urls = self._validate_entry_urls(entry)
        slug = str(entry["entity_slug"])
        title = str(entry["title"])
        ticker_nse = str(entry["ticker_nse"])
        bse_code = str(entry["bse_code"])
        isin = str(entry["isin"])
        sector = str(entry["sector"])
        mcap_cat = str(entry.get("market_cap_category", "Large Cap"))
        aliases = [str(a) for a in entry.get("aliases", [])]
        extra = STOCK_EXTRA_FACTS.get(slug, {})
        face_value = int(extra.get("face_value_inr", 1))
        indices = str(extra.get("index_membership", "NIFTY 50"))
        summary = str(extra.get("business_summary", f"Listed Indian {mcap_cat} company in the {sector} sector."))

        live_tuple = html_map.get(primary_url)

        structured_facts: dict[str, Any] = {
            "entity_slug": slug,
            "company_title": title,
            "ticker_nse": ticker_nse,
            "bse_scrip_code": bse_code,
            "isin": isin,
            "sector": sector,
            "market_cap_category": mcap_cat,
            "face_value_inr": face_value,
            "index_membership": indices,
            "settlement_cycle": "T+1 Rolling Settlement (NSE & BSE Equity Cash Segment)",
            "official_url": primary_url,
            "exchange_url": entry.get("exchange_url", ""),
            "aliases": aliases,
        }

        markdown_sections = [
            f"# {title}",
            "## Official Exchange Identifiers, ISIN, Sector & Company Profile",
            (
                f"**{title}** (Entity Slug: `{slug}`) is a **{mcap_cat}** Indian equity listed on the National Stock Exchange (NSE) "
                f"under ticker symbol **`{ticker_nse}`** and on BSE Limited under scrip code **`{bse_code}`**, with International Securities "
                f"Identification Number (ISIN) **`{isin}`**. The company operates in the **{sector}** industry vertical / sector "
                f"and is a constituent of **{indices}**. {summary} The equity shares carry a face value of **Rs. {face_value}** per share. "
                f"Delivery trades execute during 9:15 AM–3:30 PM IST market hours and settle under SEBI's mandatory **T+1 rolling settlement cycle** "
                f"to the investor's CDSL/NSDL demat account."
            ),
            (
                "| Equity Profile Field | Official Exchange Specification |\n"
                "| --- | --- |\n"
                f"| Company Name | {title} |\n"
                f"| NSE Ticker Symbol | {ticker_nse} |\n"
                f"| BSE Scrip Code | {bse_code} |\n"
                f"| ISIN Code | {isin} |\n"
                f"| Industry Sector / Vertical | {sector} |\n"
                f"| Market Cap Category | {mcap_cat} |\n"
                f"| Face Value | Rs. {face_value} |\n"
                f"| Index Membership | {indices} |\n"
                "| Settlement Cycle | T+1 Working Day (CDSL / NSDL Demat Credit) |"
            ),
        ]

        if live_tuple:
            live_excerpt = live_tuple[0][:600].strip()
            if live_excerpt:
                markdown_sections.extend(["## Live Official Page Excerpt", live_excerpt])

        markdown_body = "\n\n".join(markdown_sections)
        markdown_body, _, _ = self._firewall.scrub_inline(markdown_body)
        sha = self._compute_doc_hash(markdown_body, structured_facts)

        return NormalizedDocument(
            source_uuid=deterministic_source_uuid(primary_url),
            manifest_source_id=str(entry["source_id"]),
            url=primary_url,
            secondary_urls=secondary_urls,
            title=title,
            authority_type=str(entry["authority_type"]),
            asset_type="STOCK",
            entity_slug=slug,
            default_fact_category="company_profile",
            markdown_body=markdown_body,
            structured_facts=structured_facts,
            content_sha256=sha,
            last_checked_at=as_of,
            fetched_live_html=bool(live_tuple),
        )

    def _normalize_regulatory_or_support(
        self,
        entry: dict[str, Any],
        *,
        as_of: date,
        html_map: dict[str, tuple[str, dict[str, Any]]],
    ) -> NormalizedDocument:
        primary_url, secondary_urls = self._validate_entry_urls(entry)
        manifest_id = str(entry["source_id"])
        slug = str(entry["entity_slug"])
        title = str(entry["title"])
        authority = str(entry["authority_type"])
        asset_type = str(entry["asset_type"])
        fact_cat = str(entry.get("fact_category", "troubleshooting"))

        ref_spec = REGULATORY_AND_SUPPORT_DOCS.get(manifest_id, {})
        structured_facts: dict[str, Any] = {
            "entity_slug": slug,
            "title": title,
            "authority_type": authority,
            "asset_type": asset_type,
            "fact_category": fact_cat,
            "official_url": primary_url,
            "used_for_advice_refusal_link": bool(entry.get("used_for_advice_refusal_link", False)),
            **ref_spec.get("structured_facts", {}),
        }

        markdown_sections = [f"# {title}"]
        for sec_heading, sec_body in ref_spec.get("sections", []):
            markdown_sections.append(f"## {sec_heading}")
            markdown_sections.append(str(sec_body))

        live_tuple = html_map.get(primary_url)
        if live_tuple:
            live_excerpt = live_tuple[0][:700].strip()
            if live_excerpt:
                markdown_sections.extend(["## Live Official Page Excerpt", live_excerpt])

        markdown_body = "\n\n".join(markdown_sections)
        markdown_body, _, _ = self._firewall.scrub_inline(markdown_body)
        sha = self._compute_doc_hash(markdown_body, structured_facts)

        return NormalizedDocument(
            source_uuid=deterministic_source_uuid(primary_url),
            manifest_source_id=manifest_id,
            url=primary_url,
            secondary_urls=secondary_urls,
            title=title,
            authority_type=authority,
            asset_type=asset_type,
            entity_slug=slug,
            default_fact_category=fact_cat,
            markdown_body=markdown_body,
            structured_facts=structured_facts,
            content_sha256=sha,
            last_checked_at=as_of,
            fetched_live_html=bool(live_tuple),
        )

    @staticmethod
    def _compute_doc_hash(markdown_body: str, structured_facts: dict[str, Any]) -> str:
        canonical_payload = json.dumps(
            {
                "markdown": markdown_body,
                "facts": structured_facts,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()

    async def sync_to_database(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        fetch_live: bool = False,
        force_reindex: bool = False,
        checked_date: date | None = None,
        event_bus: Any = None,
    ) -> CorpusSyncSummary:
        """
        Executes full official corpus sync into PostgreSQL `sources` and `document_chunks`:
          1. Validates all URLs against `OfficialSourceValidator`.
          2. Optionally fetches live HTML/PDF pages and merges normalized facts.
          3. Skips re-chunking/re-embedding when `content_sha256` matches existing DB row,
             while updating `sources.last_checked_at`.
          4. Generates 768-d embeddings + PostgreSQL `to_tsvector('english', ...)` FTS vectors.
        """
        as_of = checked_date or date.today()
        live_html_cache: dict[str, tuple[str, dict[str, Any]]] = {}
        failed_urls: list[str] = []

        if fetch_live:
            all_primary_urls: list[str] = []
            for section in ("mutual_funds", "stocks", "regulatory_docs", "platform_support_docs"):
                for item in self._manifest.get(section, []):
                    all_primary_urls.append(str(item["url"]))
            live_html_cache, failed_urls = await self.fetch_live_pages(all_primary_urls)

        normalized_docs = self.build_manifest_documents(
            checked_date=as_of,
            live_html_cache=live_html_cache,
        )

        summary = CorpusSyncSummary(
            total_manifest_sources=len(normalized_docs),
            live_html_enriched_count=sum(1 for d in normalized_docs if d.fetched_live_html),
            last_checked_at=as_of.isoformat(),
            failed_urls=failed_urls,
        )

        factory = session_factory or get_async_session_factory()
        async with factory() as session:
            existing_rows = (await session.execute(select(Source))).scalars().all()
            existing_by_url: dict[str, Source] = {row.url: row for row in existing_rows}

            chunk_counts_rows = (
                await session.execute(
                    select(DocumentChunk.source_id, func.count(DocumentChunk.id)).group_by(
                        DocumentChunk.source_id
                    )
                )
            ).all()
            existing_chunk_counts: dict[uuid.UUID, int] = {
                row[0]: int(row[1]) for row in chunk_counts_rows
            }

            docs_to_embed: list[tuple[Source, NormalizedDocument, list[ChunkPayload]]] = []

            for doc in normalized_docs:
                existing = existing_by_url.get(doc.url)
                if existing is not None:
                    doc.source_uuid = existing.id
                    has_chunks = existing_chunk_counts.get(existing.id, 0) > 0
                    if (
                        not force_reindex
                        and has_chunks
                        and existing.content_sha256 == doc.content_sha256
                    ):
                        existing.last_checked_at = as_of
                        existing.is_active = True
                        existing.title = doc.title
                        summary.unchanged_sources += 1
                        continue

                    existing.title = doc.title
                    existing.authority_type = doc.authority_type
                    existing.asset_type = doc.asset_type
                    existing.entity_slug = doc.entity_slug
                    existing.content_sha256 = doc.content_sha256
                    existing.last_checked_at = as_of
                    existing.is_active = True
                    source_row = existing
                    summary.updated_sources += 1
                    summary.updated_source_ids.append(str(existing.id))
                else:
                    source_row = Source(
                        id=doc.source_uuid,
                        url=doc.url,
                        title=doc.title,
                        authority_type=doc.authority_type,
                        asset_type=doc.asset_type,
                        entity_slug=doc.entity_slug,
                        content_sha256=doc.content_sha256,
                        last_checked_at=as_of,
                        is_active=True,
                    )
                    session.add(source_row)
                    summary.inserted_sources += 1
                    summary.updated_source_ids.append(str(source_row.id))

                chunks = self._chunker.chunk_document(doc)
                # Ensure chunk metadata source_id matches persisted Source UUID
                for ch in chunks:
                    ch.metadata_json["source_id"] = str(source_row.id)
                docs_to_embed.append((source_row, doc, chunks))

            await session.flush()

            if docs_to_embed:
                flat_texts: list[str] = []
                for _, _, ch_list in docs_to_embed:
                    for ch in ch_list:
                        flat_texts.append(ch.chunk_text)

                emb_batch = await embed_texts_resilient(
                    flat_texts,
                    model_router=self._model_router,
                    pii_firewall=self._firewall,
                )
                summary.embedding_backend = emb_batch.backend

                changed_ids = [src.id for src, _, _ in docs_to_embed]
                await session.execute(
                    delete(DocumentChunk).where(DocumentChunk.source_id.in_(changed_ids))
                )

                vec_cursor = 0
                for src, doc, ch_list in docs_to_embed:
                    aliases_str = " ".join(doc.structured_facts.get("aliases", []))
                    for ch in ch_list:
                        vec = emb_batch.embeddings[vec_cursor]
                        vec_cursor += 1
                        fts_document = f"{doc.title} {doc.entity_slug} {aliases_str} {ch.chunk_text}"
                        session.add(
                            DocumentChunk(
                                id=uuid.uuid4(),
                                source_id=src.id,
                                chunk_index=ch.chunk_index,
                                chunk_text=ch.chunk_text,
                                fact_category=ch.fact_category,
                                metadata_json=ch.metadata_json,
                                embedding=vec,
                                search_tsv=func.to_tsvector(literal_column("'english'"), fts_document),
                            )
                        )
                        summary.total_chunks_written += 1

            await session.commit()

        if event_bus is not None:
            await event_bus.publish(
                CorpusRefreshedEvent(
                    source_loop_id="rag_ingestion",
                    updated_source_ids=tuple(uuid.UUID(sid) for sid in summary.updated_source_ids),
                    unchanged_count=summary.unchanged_sources,
                    failed_urls=tuple(summary.failed_urls),
                )
            )

        logger.info(
            "Corpus ETL sync completed: sources=%d (inserted=%d, updated=%d, unchanged=%d), chunks_written=%d, backend=%s",
            summary.total_manifest_sources,
            summary.inserted_sources,
            summary.updated_sources,
            summary.unchanged_sources,
            summary.total_chunks_written,
            summary.embedding_backend,
        )
        return summary


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.rag.ingestion",
        description="Official Multi-Source Corpus ETL & pgvector Indexer for The Investment Support Desk.",
    )
    parser.add_argument(
        "--sync-all",
        action="store_true",
        help="Validate, normalize, chunk, embed, and sync all ~30 MFs, ~30 Stocks, and Regulatory/Groww Help docs to PostgreSQL.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-chunking and re-embedding even if content_sha256 is unchanged.",
    )
    parser.add_argument(
        "--fetch-live",
        action="store_true",
        help="Attempt live HTTP fetch of official HTML/PDF URLs before applying structured baseline normalization.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run URL allowlist checks, normalization, and table-aware chunking in memory without writing to PostgreSQL.",
    )
    return parser


async def _run_cli(args: argparse.Namespace) -> int:
    etl = MultiSourceETL()
    if args.dry_run:
        docs = etl.build_manifest_documents()
        chunker = TableAwareSemanticChunker.from_routing_manifest()
        total_chunks = 0
        table_chunks = 0
        for d in docs:
            chs = chunker.chunk_document(d)
            total_chunks += len(chs)
            table_chunks += sum(1 for c in chs if c.contains_table)
        report = {
            "mode": "dry_run",
            "documents_normalized": len(docs),
            "total_chunks": total_chunks,
            "atomic_table_chunks": table_chunks,
            "last_checked_at": date.today().isoformat(),
        }
        print(json.dumps(report, indent=2))
        return 0

    if not args.sync_all:
        raise SystemExit("Pass --sync-all (or --dry-run) to execute the corpus ingestion pipeline.")

    summary = await etl.sync_to_database(
        fetch_live=args.fetch_live,
        force_reindex=args.force,
    )
    print(json.dumps(summary.to_dict(), indent=2))
    return 0


def main() -> None:
    parser = _build_cli_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run_cli(args)))


if __name__ == "__main__":
    main()
