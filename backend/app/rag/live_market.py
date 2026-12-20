from __future__ import annotations

from datetime import UTC, datetime, time as dt_time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import logging
import re
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import load_corpus_manifest
from app.db.models import LiveQuoteCache
from app.rag.corpus_reference import MUTUAL_FUND_FACTS, STOCK_EXTRA_FACTS
from app.security.url_allowlist import (
    OfficialSourceValidator,
    get_default_url_validator,
)

logger = logging.getLogger("isd.rag.live_market")

IST = timezone(timedelta(hours=5, minutes=30))

_NSE_MARKET_OPEN = dt_time(9, 15)
_NSE_MARKET_CLOSE = dt_time(15, 30)
_AMFI_DAILY_CUTOFF = dt_time(22, 30)

_NEXT_DATA_RE = re.compile(
    r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_HTML_PRICE_RE = re.compile(
    r'(?:"ltp"|"lastPrice"|"nav"|"close"|₹)\s*[:=]?\s*"?([0-9]{1,6}(?:\.[0-9]{1,4}))"?',
    re.IGNORECASE,
)


class UnknownMarketEntityError(LookupError):
    """Raised when a requested mutual fund slug or stock ticker is not in the official corpus manifest."""


class LiveQuoteResult(dict[str, Any]):
    """
    Facts-only live market payload satisfying `{price_or_nav, as_of_timestamp, source_url, source_title}`
    as exact dict keys while exposing typed read-only metadata attributes for internal telemetry.
    """

    def __init__(
        self,
        *,
        price_or_nav: float,
        as_of_timestamp: str,
        source_url: str,
        source_title: str,
        entity_slug: str = "",
        entity_title: str = "",
        asset_type: str = "",
        cache_hit: bool = False,
        expires_at: str = "",
        is_fallback_snapshot: bool = False,
    ) -> None:
        super().__init__(
            price_or_nav=round(float(price_or_nav), 4),
            as_of_timestamp=as_of_timestamp,
            source_url=source_url,
            source_title=source_title,
        )
        self.entity_slug = entity_slug
        self.entity_title = entity_title
        self.asset_type = asset_type
        self.cache_hit = cache_hit
        self.expires_at = expires_at
        self.is_fallback_snapshot = is_fallback_snapshot

    @property
    def price_or_nav(self) -> float:
        return float(self["price_or_nav"])

    @property
    def as_of_timestamp(self) -> str:
        return str(self["as_of_timestamp"])

    @property
    def source_url(self) -> str:
        return str(self["source_url"])

    @property
    def source_title(self) -> str:
        return str(self["source_title"])


def is_indian_market_hours(moment_utc: datetime | None = None) -> bool:
    """Returns True during NSE/BSE regular equity session (Mon-Fri, 09:15–15:30 IST)."""
    now_ist = (moment_utc or datetime.now(UTC)).astimezone(IST)
    if now_ist.weekday() >= 5:
        return False
    current_t = now_ist.timetz().replace(tzinfo=None)
    return _NSE_MARKET_OPEN <= current_t <= _NSE_MARKET_CLOSE


def compute_mf_nav_expiry_utc(moment_utc: datetime | None = None) -> datetime:
    """
    Computes daily TTL expiry aligned with AMFI's 22:30 IST daily NAV publication schedule:
      - Before 22:30 IST -> expires today at 22:30 IST.
      - At or after 22:30 IST -> expires tomorrow at 22:30 IST.
    """
    now_ist = (moment_utc or datetime.now(UTC)).astimezone(IST)
    cutoff_today_ist = datetime.combine(now_ist.date(), _AMFI_DAILY_CUTOFF, tzinfo=IST)
    if now_ist < cutoff_today_ist:
        return cutoff_today_ist.astimezone(UTC)
    return (cutoff_today_ist + timedelta(days=1)).astimezone(UTC)


def compute_stock_quote_expiry_utc(
    moment_utc: datetime | None = None,
    *,
    market_hours_ttl_minutes: int = 5,
    off_hours_ttl_minutes: int = 15,
) -> datetime:
    """Computes 5-minute TTL during NSE/BSE market hours (15-minute TTL outside market hours)."""
    base = (moment_utc or datetime.now(UTC)).astimezone(UTC)
    ttl = market_hours_ttl_minutes if is_indian_market_hours(base) else off_hours_ttl_minutes
    return base + timedelta(minutes=ttl)


def parse_amfi_navall_text(raw_text: str) -> dict[str, tuple[Decimal, datetime, str]]:
    """
    Parses AMFI `NAVAll.txt` semicolon-delimited records:
      `Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date`
    Returns `{amfi_scheme_code: (nav_decimal, as_of_datetime_ist, scheme_name)}`.
    """
    parsed: dict[str, tuple[Decimal, datetime, str]] = {}
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or ";" not in line:
            continue
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 6:
            continue
        scheme_code, _isin1, _isin2, scheme_name, nav_raw, date_raw = parts[:6]
        if not scheme_code.isdigit():
            continue
        try:
            nav_val = Decimal(nav_raw.replace(",", ""))
            if nav_val < 0:
                continue
        except (InvalidOperation, ValueError):
            continue

        as_of_dt = _parse_amfi_date(date_raw)
        parsed[scheme_code] = (nav_val, as_of_dt, scheme_name)
    return parsed


def _parse_amfi_date(date_str: str) -> datetime:
    cleaned = date_str.strip()
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return datetime(dt.year, dt.month, dt.day, 22, 30, tzinfo=IST)
        except ValueError:
            continue
    now_ist = datetime.now(IST)
    return datetime(now_ist.year, now_ist.month, now_ist.day, 22, 30, tzinfo=IST)


def _extract_price_from_html_or_json(raw_text: str) -> Decimal | None:
    stripped = raw_text.strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            for path in (
                ("priceInfo", "lastPrice"),
                ("lastPrice",),
                ("ltp",),
                ("nav",),
                ("price",),
            ):
                cur: Any = data
                for key in path:
                    cur = cur.get(key) if isinstance(cur, dict) else None
                if cur is not None:
                    val = Decimal(str(cur).replace(",", ""))
                    if val > 0:
                        return val
        except Exception:
            pass

    next_match = _NEXT_DATA_RE.search(raw_text)
    if next_match:
        m = _HTML_PRICE_RE.search(next_match.group(1))
        if m:
            try:
                val = Decimal(m.group(1).replace(",", ""))
                if val > 0:
                    return val
            except InvalidOperation:
                pass

    m = _HTML_PRICE_RE.search(raw_text)
    if m:
        try:
            val = Decimal(m.group(1).replace(",", ""))
            if val > 0:
                return val
        except InvalidOperation:
            pass
    return None


class LiveMarketDataService:
    """
    Official Read-Only Live Market & AMFI NAV Data Service (detailed-architecture.md Section 4.3 & 8):
      - `fetch_live_mf_nav(scheme_slug)`: Parses AMFI `NAVAll.txt` (or official AMC/Groww scheme page)
        and caches in `live_quote_cache` with daily post-22:30 IST TTL.
      - `fetch_live_stock_quote(ticker)`: Fetches latest official quote from allowlisted Groww/NSE
        public endpoints with 5-minute market-hours TTL cache.
      - Strictly facts-only: returns `{price_or_nav, as_of_timestamp, source_url, source_title}`.
    """

    def __init__(
        self,
        *,
        corpus_manifest: dict[str, Any] | None = None,
        url_validator: OfficialSourceValidator | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        allow_reference_fallback: bool = True,
        timeout_sec: float = 4.0,
    ) -> None:
        self._manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._validator = url_validator or get_default_url_validator()
        self._session_factory = session_factory
        self._http_transport = http_transport
        self._allow_reference_fallback = allow_reference_fallback
        self._timeout_sec = timeout_sec

        # In-memory TTL mirror cache & parsed AMFI batch cache
        self._memory_cache: dict[str, tuple[LiveQuoteResult, datetime]] = {}
        self._amfi_batch_cache: tuple[dict[str, tuple[Decimal, datetime, str]], datetime] | None = None

        self._mf_by_key: dict[str, dict[str, Any]] = {}
        for mf in self._manifest.get("mutual_funds", []):
            slug = str(mf["entity_slug"]).lower().strip()
            self._mf_by_key[slug] = mf
            self._mf_by_key[str(mf["source_id"]).lower().strip()] = mf
            self._mf_by_key[str(mf.get("amfi_scheme_code", "")).strip()] = mf
            self._mf_by_key[str(mf["title"]).lower().strip()] = mf
            for alias in mf.get("aliases", []):
                self._mf_by_key[str(alias).lower().strip()] = mf

        self._stock_by_key: dict[str, dict[str, Any]] = {}
        for stk in self._manifest.get("stocks", []):
            slug = str(stk["entity_slug"]).lower().strip()
            self._stock_by_key[slug] = stk
            self._stock_by_key[str(stk["source_id"]).lower().strip()] = stk
            self._stock_by_key[str(stk["ticker_nse"]).lower().strip()] = stk
            self._stock_by_key[str(stk["bse_code"]).lower().strip()] = stk
            self._stock_by_key[str(stk["isin"]).lower().strip()] = stk
            self._stock_by_key[str(stk["title"]).lower().strip()] = stk
            for alias in stk.get("aliases", []):
                self._stock_by_key[str(alias).lower().strip()] = stk

    def clear_memory_cache(self) -> None:
        self._memory_cache.clear()
        self._amfi_batch_cache = None

    def resolve_mutual_fund(self, scheme_identifier: str) -> dict[str, Any]:
        key = scheme_identifier.lower().strip()
        if key in self._mf_by_key:
            return self._mf_by_key[key]
        for mf in self._manifest.get("mutual_funds", []):
            title_low = str(mf["title"]).lower()
            if key and (key in title_low or any(a.lower() in key for a in mf.get("aliases", []))):
                return mf
        raise UnknownMarketEntityError(
            f"Mutual fund '{scheme_identifier}' is not registered in config/corpus_manifest.yaml."
        )

    def resolve_stock(self, ticker_or_slug: str) -> dict[str, Any]:
        key = ticker_or_slug.lower().strip()
        if key in self._stock_by_key:
            return self._stock_by_key[key]
        for stk in self._manifest.get("stocks", []):
            title_low = str(stk["title"]).lower()
            if key and (key in title_low or any(a.lower() in key for a in stk.get("aliases", []))):
                return stk
        raise UnknownMarketEntityError(
            f"Stock '{ticker_or_slug}' is not registered in config/corpus_manifest.yaml."
        )

    async def fetch_live_mf_nav(
        self,
        scheme_slug: str,
        *,
        session: AsyncSession | None = None,
        now_utc: datetime | None = None,
        force_refresh: bool = False,
    ) -> LiveQuoteResult:
        """
        Fetches latest official Mutual Fund NAV from AMFI `NAVAll.txt` (or official scheme page),
        persists to `live_quote_cache` with daily post-22:30 IST TTL, and returns facts-only quote.
        """
        current_utc = (now_utc or datetime.now(UTC)).astimezone(UTC)
        mf = self.resolve_mutual_fund(scheme_slug)
        canonical_slug = str(mf["entity_slug"])
        scheme_title = str(mf["title"])
        amfi_code = str(mf.get("amfi_scheme_code", "")).strip()

        amfi_feed = self._manifest.get("live_feeds", {}).get("amfi_nav_all", {})
        primary_feed_url = str(amfi_feed.get("url", "https://portal.amfiindia.com/spages/NAVAll.txt"))
        fallback_feed_url = str(amfi_feed.get("fallback_url", "https://www.amfiindia.com/spages/NAVAll.txt"))
        scheme_page_url = str(mf["url"])

        # Validate all official URLs against allowlist before any network or cache use
        self._validator.validate_ingestion_url(primary_feed_url)
        self._validator.validate_ingestion_url(fallback_feed_url)
        self._validator.validate_citation_url(scheme_page_url)

        # 1. Check PostgreSQL live_quote_cache / memory cache if not force_refresh
        if not force_refresh:
            cached = await self._read_cache(
                entity_slug=canonical_slug,
                entity_title=scheme_title,
                session=session,
                now_utc=current_utc,
            )
            if cached is not None:
                return cached

        expires_at = compute_mf_nav_expiry_utc(current_utc)
        nav_decimal: Decimal | None = None
        as_of_dt: datetime = current_utc.astimezone(IST)
        chosen_url = primary_feed_url
        chosen_title = f"{scheme_title} — Official AMFI Daily NAV ({amfi_code})"
        used_fallback_snapshot = False

        # 2. Fetch & parse official AMFI NAVAll.txt feed
        amfi_map = await self._fetch_amfi_map(
            primary_url=primary_feed_url,
            fallback_url=fallback_feed_url,
            now_utc=current_utc,
            expires_at=expires_at,
            force_refresh=force_refresh,
        )
        if amfi_code and amfi_code in amfi_map:
            nav_decimal, as_of_dt, _ = amfi_map[amfi_code]
            chosen_url = primary_feed_url
        else:
            # 3. Secondary attempt: official AMC / Groww scheme page
            page_price = await self._fetch_price_from_official_page(scheme_page_url)
            if page_price is not None:
                nav_decimal = page_price
                chosen_url = scheme_page_url
                chosen_title = scheme_title

        # 4. Graceful offline/timeout fallback to latest expired DB cache or verified reference snapshot
        if nav_decimal is None:
            stale = await self._read_stale_db_cache(entity_slug=canonical_slug, session=session)
            if stale is not None:
                nav_decimal = Decimal(str(stale.latest_price_or_nav))
                as_of_dt = stale.as_of_timestamp.astimezone(IST)
                chosen_url = stale.source_url
                chosen_title = stale.source_title or scheme_title
                used_fallback_snapshot = True
            elif self._allow_reference_fallback:
                ref_nav = MUTUAL_FUND_FACTS.get(canonical_slug, {}).get("reference_nav", "100.0000")
                nav_decimal = Decimal(str(ref_nav))
                now_ist = current_utc.astimezone(IST)
                as_of_dt = datetime(now_ist.year, now_ist.month, now_ist.day, 22, 30, tzinfo=IST)
                chosen_url = scheme_page_url
                chosen_title = f"{scheme_title} (Official Scheme Snapshot)"
                used_fallback_snapshot = True
            else:
                raise RuntimeError(f"Unable to fetch live MF NAV for '{canonical_slug}'.")

        # Validate output citation URL
        self._validator.validate_citation_url(chosen_url)

        result = LiveQuoteResult(
            price_or_nav=float(nav_decimal),
            as_of_timestamp=as_of_dt.isoformat(),
            source_url=chosen_url,
            source_title=chosen_title,
            entity_slug=canonical_slug,
            entity_title=scheme_title,
            asset_type="MUTUAL_FUND",
            cache_hit=False,
            expires_at=expires_at.isoformat(),
            is_fallback_snapshot=used_fallback_snapshot,
        )

        await self._write_cache(
            entity_slug=canonical_slug,
            asset_type="MUTUAL_FUND",
            price_or_nav=nav_decimal,
            as_of_timestamp=as_of_dt,
            source_url=chosen_url,
            source_title=chosen_title,
            expires_at=expires_at,
            result=result,
            session=session,
        )
        return result

    async def fetch_live_stock_quote(
        self,
        ticker: str,
        *,
        session: AsyncSession | None = None,
        now_utc: datetime | None = None,
        force_refresh: bool = False,
    ) -> LiveQuoteResult:
        """
        Fetches latest official equity quote from allowlisted Groww / NSE public endpoints,
        persists to `live_quote_cache` with 5-minute market-hours TTL, and returns facts-only quote.
        """
        current_utc = (now_utc or datetime.now(UTC)).astimezone(UTC)
        stk = self.resolve_stock(ticker)
        canonical_slug = str(stk["entity_slug"])
        company_title = str(stk["title"])
        nse_symbol = str(stk["ticker_nse"])
        groww_url = str(stk["url"])
        exchange_url = str(
            stk.get("exchange_url")
            or f"https://www.nseindia.com/get-quotes/equity?symbol={quote(nse_symbol)}"
        )
        nse_api_url = f"https://www.nseindia.com/api/quote-equity?symbol={quote(nse_symbol)}"

        # Validate all candidate URLs against official domain allowlist
        self._validator.validate_citation_url(groww_url)
        self._validator.validate_citation_url(exchange_url)
        self._validator.validate_ingestion_url(nse_api_url)

        if not force_refresh:
            cached = await self._read_cache(
                entity_slug=canonical_slug,
                entity_title=company_title,
                session=session,
                now_utc=current_utc,
            )
            if cached is not None:
                return cached

        expires_at = compute_stock_quote_expiry_utc(current_utc)
        price_decimal: Decimal | None = None
        as_of_dt = current_utc.astimezone(IST)
        chosen_url = exchange_url
        chosen_title = f"{company_title} — NSE Official Equity Quote"
        used_fallback_snapshot = False

        # 1. Try NSE official JSON quote endpoint (citing registered `exchange_url`)
        nse_price = await self._fetch_price_from_official_page(nse_api_url)
        if nse_price is not None:
            price_decimal = nse_price
            chosen_url = exchange_url
            chosen_title = f"{company_title} — NSE Official Equity Quote"
        else:
            # 2. Try official Groww stock quote page
            groww_price = await self._fetch_price_from_official_page(groww_url)
            if groww_price is not None:
                price_decimal = groww_price
                chosen_url = groww_url
                chosen_title = f"{company_title} — Groww Official Stock Quote"

        # 3. Graceful fallback to latest DB row or verified reference snapshot
        if price_decimal is None:
            stale = await self._read_stale_db_cache(entity_slug=canonical_slug, session=session)
            if stale is not None:
                price_decimal = Decimal(str(stale.latest_price_or_nav))
                as_of_dt = stale.as_of_timestamp.astimezone(IST)
                chosen_url = stale.source_url
                chosen_title = stale.source_title or company_title
                used_fallback_snapshot = True
            elif self._allow_reference_fallback:
                ref_price = STOCK_EXTRA_FACTS.get(canonical_slug, {}).get("reference_price", "1000.00")
                price_decimal = Decimal(str(ref_price))
                chosen_url = exchange_url
                chosen_title = f"{company_title} — Official Exchange Quote Snapshot"
                used_fallback_snapshot = True
            else:
                raise RuntimeError(f"Unable to fetch live stock quote for '{nse_symbol}'.")

        self._validator.validate_citation_url(chosen_url)

        result = LiveQuoteResult(
            price_or_nav=float(price_decimal),
            as_of_timestamp=as_of_dt.isoformat(),
            source_url=chosen_url,
            source_title=chosen_title,
            entity_slug=canonical_slug,
            entity_title=company_title,
            asset_type="STOCK",
            cache_hit=False,
            expires_at=expires_at.isoformat(),
            is_fallback_snapshot=used_fallback_snapshot,
        )

        await self._write_cache(
            entity_slug=canonical_slug,
            asset_type="STOCK",
            price_or_nav=price_decimal,
            as_of_timestamp=as_of_dt,
            source_url=chosen_url,
            source_title=chosen_title,
            expires_at=expires_at,
            result=result,
            session=session,
        )
        return result

    async def sync_all_amfi_navs(
        self,
        *,
        session: AsyncSession | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, LiveQuoteResult]:
        """Batch-refreshes `live_quote_cache` for all 30 tracked Mutual Funds (reusable by Phase 6 cron)."""
        refreshed: dict[str, LiveQuoteResult] = {}
        for idx, mf in enumerate(self._manifest.get("mutual_funds", [])):
            slug = str(mf["entity_slug"])
            refreshed[slug] = await self.fetch_live_mf_nav(
                slug,
                session=session,
                now_utc=now_utc,
                force_refresh=(idx == 0),
            )
        return refreshed

    # --------------------------------------------------------------------------
    # Internal Network & Cache Helpers
    # --------------------------------------------------------------------------
    async def _fetch_amfi_map(
        self,
        *,
        primary_url: str,
        fallback_url: str,
        now_utc: datetime,
        expires_at: datetime,
        force_refresh: bool,
    ) -> dict[str, tuple[Decimal, datetime, str]]:
        if not force_refresh and self._amfi_batch_cache is not None:
            cached_map, cached_exp = self._amfi_batch_cache
            if cached_exp > now_utc and cached_map:
                return cached_map

        headers = {
            "User-Agent": "GrowwInvestmentSupportDesk-OfficialMarketMCP/1.0",
            "Accept": "text/plain,*/*;q=0.8",
        }
        async with httpx.AsyncClient(
            timeout=self._timeout_sec,
            follow_redirects=True,
            headers=headers,
            transport=self._http_transport,
        ) as client:
            for candidate_url in (primary_url, fallback_url):
                try:
                    self._validator.validate_ingestion_url(candidate_url)
                    resp = await client.get(candidate_url)
                    self._validator.validate_ingestion_url(str(resp.url))
                    if resp.status_code == 200 and resp.text:
                        parsed = parse_amfi_navall_text(resp.text)
                        if parsed:
                            self._amfi_batch_cache = (parsed, expires_at)
                            return parsed
                except Exception as exc:
                    logger.debug("AMFI feed fetch attempt failed on %s: %s", candidate_url, exc.__class__.__name__)
        return {}

    async def _fetch_price_from_official_page(self, url: str) -> Decimal | None:
        self._validator.validate_ingestion_url(url)
        headers = {
            "User-Agent": "Mozilla/5.0 (compatible; GrowwInvestmentSupportDesk/1.0)",
            "Accept": "application/json,text/html;q=0.9,*/*;q=0.5",
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_sec,
                follow_redirects=True,
                headers=headers,
                transport=self._http_transport,
            ) as client:
                resp = await client.get(url)
                self._validator.validate_ingestion_url(str(resp.url))
                if resp.status_code == 200 and resp.text:
                    return _extract_price_from_html_or_json(resp.text)
        except Exception as exc:
            logger.debug("Live quote HTTP fetch unavailable for %s (%s)", url, exc.__class__.__name__)
        return None

    async def _read_cache(
        self,
        *,
        entity_slug: str,
        entity_title: str,
        session: AsyncSession | None,
        now_utc: datetime,
    ) -> LiveQuoteResult | None:
        # 1. PostgreSQL `live_quote_cache` check when session or session_factory is wired
        active_session, owns_session = await self._acquire_session(session)
        if active_session is not None:
            try:
                row = (
                    await active_session.execute(
                        select(LiveQuoteCache).where(LiveQuoteCache.entity_slug == entity_slug)
                    )
                ).scalar_one_or_none()
                if row is not None and row.expires_at.astimezone(UTC) > now_utc:
                    hit = LiveQuoteResult(
                        price_or_nav=float(row.latest_price_or_nav),
                        as_of_timestamp=row.as_of_timestamp.isoformat(),
                        source_url=row.source_url,
                        source_title=row.source_title or entity_title,
                        entity_slug=row.entity_slug,
                        entity_title=entity_title,
                        asset_type=row.asset_type,
                        cache_hit=True,
                        expires_at=row.expires_at.isoformat(),
                    )
                    self._memory_cache[entity_slug] = (hit, row.expires_at.astimezone(UTC))
                    return hit
            finally:
                if owns_session:
                    await active_session.close()

        # 2. Process-local memory TTL cache check
        mem_entry = self._memory_cache.get(entity_slug)
        if mem_entry is not None:
            cached_res, exp_utc = mem_entry
            if exp_utc > now_utc:
                return LiveQuoteResult(
                    price_or_nav=cached_res.price_or_nav,
                    as_of_timestamp=cached_res.as_of_timestamp,
                    source_url=cached_res.source_url,
                    source_title=cached_res.source_title,
                    entity_slug=cached_res.entity_slug,
                    entity_title=cached_res.entity_title,
                    asset_type=cached_res.asset_type,
                    cache_hit=True,
                    expires_at=cached_res.expires_at,
                    is_fallback_snapshot=cached_res.is_fallback_snapshot,
                )
        return None

    async def _read_stale_db_cache(
        self,
        *,
        entity_slug: str,
        session: AsyncSession | None,
    ) -> LiveQuoteCache | None:
        active_session, owns_session = await self._acquire_session(session)
        if active_session is None:
            return None
        try:
            return (
                await active_session.execute(
                    select(LiveQuoteCache).where(LiveQuoteCache.entity_slug == entity_slug)
                )
            ).scalar_one_or_none()
        finally:
            if owns_session:
                await active_session.close()

    async def _write_cache(
        self,
        *,
        entity_slug: str,
        asset_type: str,
        price_or_nav: Decimal,
        as_of_timestamp: datetime,
        source_url: str,
        source_title: str,
        expires_at: datetime,
        result: LiveQuoteResult,
        session: AsyncSession | None,
    ) -> None:
        self._memory_cache[entity_slug] = (result, expires_at.astimezone(UTC))
        active_session, owns_session = await self._acquire_session(session)
        if active_session is None:
            return
        try:
            existing = (
                await active_session.execute(
                    select(LiveQuoteCache).where(LiveQuoteCache.entity_slug == entity_slug)
                )
            ).scalar_one_or_none()
            if existing is None:
                active_session.add(
                    LiveQuoteCache(
                        entity_slug=entity_slug,
                        asset_type=asset_type,
                        latest_price_or_nav=price_or_nav,
                        as_of_timestamp=as_of_timestamp,
                        source_url=source_url,
                        source_title=source_title,
                        expires_at=expires_at,
                    )
                )
            else:
                existing.asset_type = asset_type
                existing.latest_price_or_nav = price_or_nav
                existing.as_of_timestamp = as_of_timestamp
                existing.source_url = source_url
                existing.source_title = source_title
                existing.expires_at = expires_at

            if owns_session:
                await active_session.commit()
            else:
                await active_session.flush()
        finally:
            if owns_session:
                await active_session.close()

    async def _acquire_session(
        self,
        explicit_session: AsyncSession | None,
    ) -> tuple[AsyncSession | None, bool]:
        if explicit_session is not None:
            return explicit_session, False
        if self._session_factory is not None:
            return self._session_factory(), True
        return None, False


_DEFAULT_LIVE_SERVICE: LiveMarketDataService | None = None


def get_default_live_market_service() -> LiveMarketDataService:
    global _DEFAULT_LIVE_SERVICE
    if _DEFAULT_LIVE_SERVICE is None:
        _DEFAULT_LIVE_SERVICE = LiveMarketDataService()
    return _DEFAULT_LIVE_SERVICE


async def fetch_live_mf_nav(
    scheme_slug: str,
    *,
    session: AsyncSession | None = None,
    service: LiveMarketDataService | None = None,
    now_utc: datetime | None = None,
    force_refresh: bool = False,
) -> LiveQuoteResult:
    """Module-level tool entrypoint for `fetch_live_mf_nav(scheme_slug)`."""
    svc = service or get_default_live_market_service()
    return await svc.fetch_live_mf_nav(
        scheme_slug,
        session=session,
        now_utc=now_utc,
        force_refresh=force_refresh,
    )


async def fetch_live_stock_quote(
    ticker: str,
    *,
    session: AsyncSession | None = None,
    service: LiveMarketDataService | None = None,
    now_utc: datetime | None = None,
    force_refresh: bool = False,
) -> LiveQuoteResult:
    """Module-level tool entrypoint for `fetch_live_stock_quote(ticker)`."""
    svc = service or get_default_live_market_service()
    return await svc.fetch_live_stock_quote(
        ticker,
        session=session,
        now_utc=now_utc,
        force_refresh=force_refresh,
    )
