from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
import json
import logging
import re
from typing import Any

import httpx
import mcp
from mcp.server import MCPServer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings, load_corpus_manifest
from app.rag.corpus_reference import MUTUAL_FUND_FACTS, STOCK_EXTRA_FACTS
from app.rag.live_market import (
    LiveMarketDataService,
    LiveQuoteResult,
    UnknownMarketEntityError,
)
from app.security.log_sanitizer import PIILeakageException, assert_state_checkpoint_clean
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import (
    OfficialSourceValidator,
    get_default_url_validator,
)

logger = logging.getLogger("isd.mcp.read_clients")

# ==============================================================================
# Strict Read-Only MCP Tool Allowlists (Least Privilege)
# ==============================================================================

READ_ONLY_MARKET_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "fetch_live_mf_nav",
        "fetch_live_stock_quote",
    }
)

READ_ONLY_KITE_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "get_equity_holdings",
        "get_mf_holdings",
    }
)

PORTFOLIO_FACTS_DISCLAIMER = "Facts-Only Diagnostic — Zero Data Stored — Not Investment Advice"

_UNKNOWN_ENTITY_ERR_PREFIX = "UNKNOWN_MARKET_ENTITY::"

# Ephemeral per-coroutine ContextVars so active DB sessions (for cache lookup) and
# ephemeral Kite OAuth tokens never serialize into logs, persistent attributes, or DB tables.
_ACTIVE_MARKET_DB_SESSION: ContextVar[AsyncSession | None] = ContextVar(
    "active_market_db_session",
    default=None,
)
_EPHEMERAL_KITE_AUTH_CTX: ContextVar[dict[str, Any] | None] = ContextVar(
    "ephemeral_kite_auth_ctx",
    default=None,
)


class MCPClientError(RuntimeError):
    """Base error raised on MCP transport, schema, or tool execution failures."""


class MCPToolNotAllowedError(PermissionError):
    """Raised when attempting to invoke or expose a tool outside the strict MCP allowlist."""


def _extract_mcp_json_payload(call_result: Any) -> dict[str, Any]:
    """Parses JSON content returned by `mcp.Client.call_tool(...)`."""
    is_error = bool(getattr(call_result, "is_error", False))
    texts: list[str] = []
    for block in getattr(call_result, "content", []) or []:
        txt = getattr(block, "text", None)
        if txt is not None:
            texts.append(str(txt))

    joined = "\n".join(texts).strip()
    if is_error:
        if _UNKNOWN_ENTITY_ERR_PREFIX in joined:
            detail = joined.split(_UNKNOWN_ENTITY_ERR_PREFIX, 1)[1].strip()
            raise UnknownMarketEntityError(detail or "Unknown market entity.")
        raise MCPClientError(f"MCP tool returned error: {joined[:240]}")

    structured = getattr(call_result, "structured_content", None)
    if isinstance(structured, dict):
        if structured.get("_error_code") == "UNKNOWN_MARKET_ENTITY":
            raise UnknownMarketEntityError(str(structured.get("detail") or "Unknown market entity."))
        return structured

    if not joined:
        return {}
    try:
        parsed = json.loads(joined)
    except json.JSONDecodeError as exc:
        raise MCPClientError("Invalid JSON payload returned by read-only MCP server.") from exc
    if isinstance(parsed, dict):
        if parsed.get("_error_code") == "UNKNOWN_MARKET_ENTITY":
            raise UnknownMarketEntityError(str(parsed.get("detail") or "Unknown market entity."))
        return parsed
    return {"items": parsed}


# ==============================================================================
# 1. Official Market & NAV Read-Only MCP Server + Client (`market-data-mcp`)
# ==============================================================================


def build_market_data_mcp_server(
    live_market_service: LiveMarketDataService,
) -> MCPServer:
    """
    Wraps `LiveMarketDataService` inside an official Python `mcp` SDK `MCPServer`
    named `market-data-mcp` exposing strictly the 2 read-only tools:
      - `fetch_live_mf_nav(scheme_slug, force_refresh=False)`
      - `fetch_live_stock_quote(ticker, force_refresh=False)`
    """
    server = MCPServer(
        name="market-data-mcp",
        version="1.0.0",
        instructions="Read-only official AMFI Mutual Fund NAV and NSE/Groww Equity Quote MCP server.",
    )

    @server.tool(
        name="fetch_live_mf_nav",
        description="Fetch latest official AMFI / AMC Mutual Fund NAV (facts-only, daily post-22:30 IST TTL).",
    )
    async def fetch_live_mf_nav(scheme_slug: str, force_refresh: bool = False) -> dict[str, Any]:
        active_session = _ACTIVE_MARKET_DB_SESSION.get(None)
        try:
            res = await live_market_service.fetch_live_mf_nav(
                scheme_slug,
                session=active_session,
                force_refresh=force_refresh,
            )
        except UnknownMarketEntityError as exc:
            return {
                "_error_code": "UNKNOWN_MARKET_ENTITY",
                "detail": str(exc),
            }
        return _serialize_live_quote_result(res)

    @server.tool(
        name="fetch_live_stock_quote",
        description="Fetch latest official NSE / Groww equity quote (facts-only, 5-min market-hours TTL).",
    )
    async def fetch_live_stock_quote(ticker: str, force_refresh: bool = False) -> dict[str, Any]:
        active_session = _ACTIVE_MARKET_DB_SESSION.get(None)
        try:
            res = await live_market_service.fetch_live_stock_quote(
                ticker,
                session=active_session,
                force_refresh=force_refresh,
            )
        except UnknownMarketEntityError as exc:
            return {
                "_error_code": "UNKNOWN_MARKET_ENTITY",
                "detail": str(exc),
            }
        return _serialize_live_quote_result(res)

    return server


def _serialize_live_quote_result(res: LiveQuoteResult) -> dict[str, Any]:
    return {
        "price_or_nav": res.price_or_nav,
        "as_of_timestamp": res.as_of_timestamp,
        "source_url": res.source_url,
        "source_title": res.source_title,
        "entity_slug": res.entity_slug,
        "entity_title": res.entity_title,
        "asset_type": res.asset_type,
        "cache_hit": res.cache_hit,
        "expires_at": res.expires_at,
        "is_fallback_snapshot": res.is_fallback_snapshot,
    }


def _deserialize_live_quote_result(
    payload: dict[str, Any],
    url_validator: OfficialSourceValidator,
) -> LiveQuoteResult:
    source_url = str(payload["source_url"])
    url_validator.validate_citation_url(source_url)
    return LiveQuoteResult(
        price_or_nav=float(payload["price_or_nav"]),
        as_of_timestamp=str(payload["as_of_timestamp"]),
        source_url=source_url,
        source_title=str(payload["source_title"]),
        entity_slug=str(payload.get("entity_slug") or ""),
        entity_title=str(payload.get("entity_title") or ""),
        asset_type=str(payload.get("asset_type") or ""),
        cache_hit=bool(payload.get("cache_hit", False)),
        expires_at=str(payload.get("expires_at") or ""),
        is_fallback_snapshot=bool(payload.get("is_fallback_snapshot", False)),
    )


class MarketDataMCPClient:
    """
    Standardized Read-Only MCP Client Adapter (`market-data-mcp`) consumed by the
    Response Loop Agentic RAG Agent (`rag_agent.py`) and `TwoTierAgenticRetriever`:
      - Connects via official `mcp.Client` over the `market-data-mcp` server (or remote HTTP/stdio MCP endpoint).
      - Enforces strict read-only tool allowlist (`READ_ONLY_MARKET_MCP_TOOLS`).
      - Validates Zero-PII on tool arguments and official domain allowlisting on returned URLs.
    """

    server_name: str = "market-data-mcp"
    allowed_tools: frozenset[str] = READ_ONLY_MARKET_MCP_TOOLS

    def __init__(
        self,
        *,
        live_market_service: LiveMarketDataService | None = None,
        mcp_target: MCPServer | mcp.StdioServerParameters | str | None = None,
        corpus_manifest: dict[str, Any] | None = None,
        pii_firewall: PIIFirewall | None = None,
        url_validator: OfficialSourceValidator | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._validator = url_validator or get_default_url_validator()
        self._manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._live_market = live_market_service or LiveMarketDataService(
            corpus_manifest=self._manifest,
            url_validator=self._validator,
            session_factory=session_factory,
        )
        self._server_target: Any = mcp_target or build_market_data_mcp_server(self._live_market)
        self._call_count: int = 0

    @property
    def live_market_service(self) -> LiveMarketDataService:
        return self._live_market

    @property
    def call_count(self) -> int:
        return self._call_count

    async def list_allowed_tools(self) -> list[str]:
        """Connects via `mcp.Client` and returns verified allowlisted tool names."""
        async with mcp.Client(self._server_target) as client:
            tools_res = await client.list_tools()
            discovered = [str(t.name) for t in tools_res.tools]
        disallowed = [name for name in discovered if name not in self.allowed_tools]
        if disallowed:
            raise MCPToolNotAllowedError(
                f"Server '{self.server_name}' exposed non-allowlisted tools: {disallowed}"
            )
        return discovered

    async def call_read_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        if tool_name not in self.allowed_tools:
            raise MCPToolNotAllowedError(
                f"Tool '{tool_name}' is blocked by '{self.server_name}' allowlist "
                f"(allowed: {sorted(self.allowed_tools)})."
            )

        assert_state_checkpoint_clean(
            arguments,
            checkpoint_name=f"market_data_mcp.{tool_name}.args",
            firewall=self._firewall,
        )

        token = _ACTIVE_MARKET_DB_SESSION.set(session)
        try:
            async with mcp.Client(self._server_target) as client:
                result = await client.call_tool(tool_name, arguments)
                self._call_count += 1
        finally:
            _ACTIVE_MARKET_DB_SESSION.reset(token)
        return _extract_mcp_json_payload(result)

    async def fetch_live_mf_nav(
        self,
        scheme_slug: str,
        *,
        session: AsyncSession | None = None,
        force_refresh: bool = False,
    ) -> LiveQuoteResult:
        scan = self._firewall.scan(scheme_slug)
        if scan.contains_pii:
            raise PIILeakageException(
                boundary="market_data_mcp",
                field_name="scheme_slug",
                categories=scan.detected_categories,
            )
        payload = await self.call_read_tool(
            "fetch_live_mf_nav",
            {"scheme_slug": scheme_slug, "force_refresh": bool(force_refresh)},
            session=session,
        )
        return _deserialize_live_quote_result(payload, self._validator)

    async def fetch_live_stock_quote(
        self,
        ticker: str,
        *,
        session: AsyncSession | None = None,
        force_refresh: bool = False,
    ) -> LiveQuoteResult:
        scan = self._firewall.scan(ticker)
        if scan.contains_pii:
            raise PIILeakageException(
                boundary="market_data_mcp",
                field_name="ticker",
                categories=scan.detected_categories,
            )
        payload = await self.call_read_tool(
            "fetch_live_stock_quote",
            {"ticker": ticker, "force_refresh": bool(force_refresh)},
            session=session,
        )
        return _deserialize_live_quote_result(payload, self._validator)


# ==============================================================================
# 2. Optional Ephemeral Read-Only Zerodha Kite Portfolio MCP (`kite-portfolio-mcp`)
# ==============================================================================

# Anonymized keys NEVER retained in memory after raw Kite response parsing
_STRIPPED_BROKER_IDENTIFIER_KEYS: frozenset[str] = frozenset(
    {
        "account_id",
        "bo_id",
        "client_id",
        "demat_account",
        "dp_id",
        "email",
        "folio",
        "folio_number",
        "mobile",
        "pan",
        "phone",
        "user_id",
        "user_name",
    }
)

# Deterministic demo holdings used ONLY when `demo_mode=True` or `MCP_DRY_RUN=true` sandbox token is supplied
_EPHEMERAL_DEMO_EQUITY_HOLDINGS: tuple[dict[str, Any], ...] = (
    {
        "tradingsymbol": "TCS",
        "isin": "INE467B01029",
        "quantity": 25,
        "last_price": 4145.60,
    },
    {
        "tradingsymbol": "HDFCBANK",
        "isin": "INE040A01034",
        "quantity": 60,
        "last_price": 1792.35,
    },
    {
        "tradingsymbol": "RELIANCE",
        "isin": "INE002A01018",
        "quantity": 40,
        "last_price": 1286.50,
    },
)

_EPHEMERAL_DEMO_MF_HOLDINGS: tuple[dict[str, Any], ...] = (
    {
        "scheme_slug": "hdfc-mid-cap",
        "fund": "HDFC Mid-Cap Opportunities Fund - Direct Plan Growth",
        "plan_type": "DIRECT",
        "quantity": 620.0,
        "last_price": 198.4520,
        "holding_days": 140,
    },
    {
        "scheme_slug": "hdfc-balanced-advantage",
        "fund": "HDFC Balanced Advantage Fund - Direct Plan Growth",
        "plan_type": "DIRECT",
        "quantity": 250.0,
        "last_price": 518.6340,
        "holding_days": 420,
    },
    {
        "scheme_slug": "hdfc-small-cap",
        "fund": "HDFC Small Cap Fund - Direct Plan Growth",
        "plan_type": "DIRECT",
        "quantity": 75.0,
        "last_price": 142.8500,
        "holding_days": 210,
    },
)


def _scrub_broker_holding_dict(raw_item: dict[str, Any], firewall: PIIFirewall) -> dict[str, Any]:
    """Strips account/folio/client identifiers in-memory immediately upon reading broker JSON."""
    clean: dict[str, Any] = {}
    for k, v in raw_item.items():
        key_low = str(k).strip().lower()
        if key_low in _STRIPPED_BROKER_IDENTIFIER_KEYS:
            continue
        if isinstance(v, str):
            clean[k] = firewall.scrub(v).sanitized_text
        elif isinstance(v, (int, float, bool)) or v is None:
            clean[k] = v
    return clean


def build_kite_portfolio_mcp_server(
    *,
    pii_firewall: PIIFirewall | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    timeout_sec: float = 5.0,
) -> MCPServer:
    """
    Ephemeral Read-Only Zerodha Kite Portfolio MCP Server (`kite-portfolio-mcp`):
      - Exposes strictly `get_equity_holdings` and `get_mf_holdings` (zero write/order tools).
      - Reads OAuth credentials solely from short-lived per-request `_EPHEMERAL_KITE_AUTH_CTX`
        `ContextVar`; never persists or logs tokens, client IDs, folios, or holdings.
    """
    fw = pii_firewall or get_default_pii_firewall()
    server = MCPServer(
        name="kite-portfolio-mcp",
        version="1.0.0",
        instructions="Opt-in ephemeral read-only Zerodha Kite portfolio holdings MCP server.",
    )

    async def _fetch_kite_endpoint(path: str) -> list[dict[str, Any]]:
        ctx = _EPHEMERAL_KITE_AUTH_CTX.get(None) or {}
        if ctx.get("demo_mode"):
            source = (
                _EPHEMERAL_DEMO_EQUITY_HOLDINGS
                if "mf" not in path
                else _EPHEMERAL_DEMO_MF_HOLDINGS
            )
            return [_scrub_broker_holding_dict(dict(item), fw) for item in source]

        override_key = "equity_holdings" if "mf" not in path else "mf_holdings"
        if isinstance(ctx.get(override_key), list):
            return [
                _scrub_broker_holding_dict(dict(item), fw)
                for item in ctx[override_key]
                if isinstance(item, dict)
            ]

        access_token = str(ctx.get("access_token") or "").strip()
        api_key = str(ctx.get("api_key") or "").strip()
        if not access_token:
            raise MCPClientError("Missing ephemeral Kite OAuth access_token in session context.")

        auth_header = (
            f"token {api_key}:{access_token}"
            if api_key
            else f"Bearer {access_token}"
        )
        headers = {
            "X-Kite-Version": "3",
            "Authorization": auth_header,
            "Accept": "application/json",
        }
        url = f"https://api.kite.trade{path}"
        async with httpx.AsyncClient(
            timeout=timeout_sec,
            headers=headers,
            transport=http_transport,
        ) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                raise MCPClientError(
                    f"Kite read-only holdings API returned HTTP {resp.status_code}."
                )
            body = resp.json()
            raw_list = body.get("data", []) if isinstance(body, dict) else []
            if not isinstance(raw_list, list):
                return []
            return [
                _scrub_broker_holding_dict(dict(item), fw)
                for item in raw_list
                if isinstance(item, dict)
            ]

    @server.tool(
        name="get_equity_holdings",
        description="Read-only ephemeral fetch of anonymized NSE/BSE equity holdings.",
    )
    async def get_equity_holdings() -> dict[str, Any]:
        items = await _fetch_kite_endpoint("/portfolio/holdings")
        return {"holdings": items}

    @server.tool(
        name="get_mf_holdings",
        description="Read-only ephemeral fetch of anonymized Mutual Fund holdings.",
    )
    async def get_mf_holdings() -> dict[str, Any]:
        items = await _fetch_kite_endpoint("/mf/holdings")
        return {"holdings": items}

    return server


def _classify_mf_asset_bucket(category: str) -> str:
    cat_low = category.lower()
    if any(k in cat_low for k in ("debt", "liquid", "overnight", "money market", "gilt", "corporate bond", "short duration")):
        return "DEBT"
    if any(k in cat_low for k in ("hybrid", "balanced", "dynamic asset", "multi asset", "arbitrage")):
        return "HYBRID"
    return "EQUITY"


def _parse_exit_load_window_days(exit_load_text: str, category: str) -> tuple[int, bool]:
    """
    Deterministically parses official exit-load free window (days) and statutory ELSS lock-in flag
    from corpus reference scheme rules.
    """
    cat_low = category.lower()
    txt_low = exit_load_text.lower()
    if "elss" in cat_low or "3-year statutory lock-in" in txt_low or "3 year lock-in" in txt_low:
        return 1095, True
    if txt_low.startswith("nil") or "no exit load" in txt_low.split(";")[0]:
        return 0, False
    m_days = re.search(r"within\s+(\d+)\s+days?", txt_low)
    if m_days:
        return int(m_days.group(1)), False
    m_months = re.search(r"within\s+(\d+)\s+months?", txt_low)
    if m_months:
        return int(m_months.group(1)) * 30, False
    m_years = re.search(r"within\s+(\d+)\s+years?", txt_low)
    if m_years:
        return int(m_years.group(1)) * 365, False
    if "1 year" in txt_low or "12 months" in txt_low or "365 days" in txt_low:
        return 365, False
    return 0, False


def _parse_ter_percent(ter_str: str) -> float | None:
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*%", str(ter_str or ""))
    return float(m.group(1)) if m else None


@dataclass(slots=True)
class PortfolioFactsReport:
    """
    Facts-Only Ephemeral Portfolio Diagnostic Summary (`detailed-architecture.md` Section 8.3 & 11.2):
      - Asset-class split (Equity vs. Debt vs. Hybrid)
      - Equity sector concentration
      - Value-weighted Mutual Fund Total Expense Ratio (TER)
      - Upcoming exit-load free windows & statutory lock-in awareness
      - Zero advice, zero return forecasts, zero database or log persistence.
    """

    disclaimer: str
    session_mode: str
    zero_persistence_verified: bool
    total_portfolio_value_inr: float
    asset_allocation: dict[str, dict[str, float]]
    equity_sector_concentration: list[dict[str, Any]]
    mutual_fund_fee_Diagnostic: dict[str, Any]
    exit_load_windows: list[dict[str, Any]]
    official_educational_reference: dict[str, str] = field(
        default_factory=lambda: {
            "title": "AMFI Investor Corner — Mutual Fund Expense Ratio & Exit Load Guide",
            "url": "https://www.amfiindia.com/investor-corner/knowledge-center/what-are-mutual-funds-new.html",
        }
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "disclaimer": self.disclaimer,
            "session_mode": self.session_mode,
            "zero_persistence_verified": self.zero_persistence_verified,
            "total_portfolio_value_inr": self.total_portfolio_value_inr,
            "asset_allocation": self.asset_allocation,
            "equity_sector_concentration": list(self.equity_sector_concentration),
            "mutual_fund_ter_summary": dict(self.mutual_fund_fee_Diagnostic),
            "exit_load_windows": list(self.exit_load_windows),
            "official_educational_reference": dict(self.official_educational_reference),
        }


class KitePortfolioMCPClient:
    """
    Opt-In Ephemeral Read-Only Zerodha Kite Portfolio MCP Client (`read_clients.py`):
      - Executes strictly in request memory via `mcp.Client` against `kite-portfolio-mcp`
        (or configured `KITE_MCP_SERVER_URL`).
      - Never writes OAuth tokens, client IDs, folios, or holdings to PostgreSQL or logs.
    """

    server_name: str = "kite-portfolio-mcp"
    allowed_tools: frozenset[str] = READ_ONLY_KITE_MCP_TOOLS

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        mcp_target: MCPServer | mcp.StdioServerParameters | str | None = None,
        corpus_manifest: dict[str, Any] | None = None,
        pii_firewall: PIIFirewall | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        target = mcp_target or (self._settings.kite_mcp_server_url.strip() or None)
        self._server_target: Any = target or build_kite_portfolio_mcp_server(
            pii_firewall=self._firewall,
            http_transport=http_transport,
        )

        # Build fast lookup maps from official corpus manifest
        self._stock_by_symbol: dict[str, dict[str, Any]] = {}
        for stk in self._manifest.get("stocks", []):
            self._stock_by_symbol[str(stk.get("ticker_nse", "")).upper()] = stk
            self._stock_by_symbol[str(stk.get("isin", "")).upper()] = stk
            self._stock_by_symbol[str(stk.get("entity_slug", "")).lower()] = stk

        self._mf_by_lookup: dict[str, dict[str, Any]] = {}
        for mf in self._manifest.get("mutual_funds", []):
            slug = str(mf["entity_slug"]).lower()
            self._mf_by_lookup[slug] = mf
            self._mf_by_lookup[str(mf["title"]).lower()] = mf
            if mf.get("amfi_scheme_code"):
                self._mf_by_lookup[str(mf["amfi_scheme_code"]).strip()] = mf

    async def compute_ephemeral_portfolio_facts(
        self,
        *,
        kite_access_token: str | None = None,
        kite_api_key: str | None = None,
        demo_mode: bool = False,
        ephemeral_equity_holdings: list[dict[str, Any]] | None = None,
        ephemeral_mf_holdings: list[dict[str, Any]] | None = None,
        as_of_date: date | None = None,
    ) -> PortfolioFactsReport:
        """
        Fetches equity & MF holdings via `kite-portfolio-mcp` inside a short-lived `ContextVar`
        that is scrubbed and reset in `finally`, returning strictly descriptive portfolio facts.
        """
        use_demo = bool(
            demo_mode
            or (
                kite_access_token
                and kite_access_token.strip().startswith("kite_demo_")
                and self._settings.mcp_dry_run
            )
        )
        has_inline_snapshot = (
            ephemeral_equity_holdings is not None or ephemeral_mf_holdings is not None
        )
        if not use_demo and not has_inline_snapshot and not (kite_access_token and kite_access_token.strip()):
            raise ValueError(
                "Opt-in Kite OAuth `access_token` (or `demo_mode=true` for sandbox diagnostic) is required."
            )

        ephemeral_ctx: dict[str, Any] = {
            "access_token": (kite_access_token or "").strip(),
            "api_key": (kite_api_key or "").strip(),
            "demo_mode": use_demo,
            "equity_holdings": ephemeral_equity_holdings,
            "mf_holdings": ephemeral_mf_holdings,
        }
        ctx_token = _EPHEMERAL_KITE_AUTH_CTX.set(ephemeral_ctx)
        disallowed_tool: str | None = None
        eq_res: Any = None
        mf_res: Any = None
        try:
            async with mcp.Client(self._server_target) as client:
                tools_res = await client.list_tools()
                for tool in tools_res.tools:
                    if str(tool.name) not in self.allowed_tools:
                        disallowed_tool = str(tool.name)
                        break
                if disallowed_tool is None:
                    eq_res = await client.call_tool("get_equity_holdings", {})
                    mf_res = await client.call_tool("get_mf_holdings", {})
        finally:
            # Wipe ephemeral credentials immediately in-place before resetting ContextVar
            ephemeral_ctx.clear()
            _EPHEMERAL_KITE_AUTH_CTX.reset(ctx_token)

        if disallowed_tool is not None:
            raise MCPToolNotAllowedError(
                f"Kite MCP server exposed disallowed non-read-only tool '{disallowed_tool}'."
            )
        eq_holdings = _extract_mcp_json_payload(eq_res).get("holdings", [])
        mf_holdings = _extract_mcp_json_payload(mf_res).get("holdings", [])

        ref_date = as_of_date or date.today()
        session_mode = (
            "ephemeral_demo_sandbox"
            if use_demo
            else ("ephemeral_inline_snapshot" if has_inline_snapshot else "ephemeral_kite_oauth")
        )
        report = self._aggregate_facts(
            eq_holdings=eq_holdings,
            mf_holdings=mf_holdings,
            ref_date=ref_date,
            session_mode=session_mode,
        )

        # Final Layer-4 Zero-PII assertion on outbound diagnostic dictionary
        assert_state_checkpoint_clean(
            report.to_dict(),
            checkpoint_name="kite_portfolio_mcp.outbound_facts",
            firewall=self._firewall,
        )
        return report

    def _aggregate_facts(
        self,
        *,
        eq_holdings: list[dict[str, Any]],
        mf_holdings: list[dict[str, Any]],
        ref_date: date,
        session_mode: str,
    ) -> PortfolioFactsReport:
        bucket_values: dict[str, float] = {"EQUITY": 0.0, "DEBT": 0.0, "HYBRID": 0.0}
        sector_values: dict[str, float] = {}
        total_equity_stocks_val = 0.0

        # 1. Direct Equity Holdings -> Asset Class (EQUITY) & Sector Concentration
        for item in eq_holdings:
            clean_item = _scrub_broker_holding_dict(item, self._firewall)
            qty = max(0.0, float(clean_item.get("quantity") or 0.0))
            price = max(0.0, float(clean_item.get("last_price") or clean_item.get("current_price") or 0.0))
            val = float(clean_item.get("current_value_inr") or (qty * price))
            if val <= 0:
                continue

            symbol = str(clean_item.get("tradingsymbol") or clean_item.get("ticker") or "").upper().strip()
            isin = str(clean_item.get("isin") or "").upper().strip()
            slug = str(clean_item.get("entity_slug") or "").lower().strip()
            stk_meta = (
                self._stock_by_symbol.get(symbol)
                or self._stock_by_symbol.get(isin)
                or self._stock_by_symbol.get(slug)
                or {}
            )
            extra = STOCK_EXTRA_FACTS.get(str(stk_meta.get("entity_slug") or slug), {})
            sector = str(
                clean_item.get("sector")
                or stk_meta.get("sector")
                or extra.get("sector")
                or "Unclassified Equity"
            )
            bucket_values["EQUITY"] += val
            total_equity_stocks_val += val
            sector_values[sector] = sector_values.get(sector, 0.0) + val

        # 2. Mutual Fund Holdings -> Asset Class, Weighted TER, and Exit-Load Windows
        total_mf_val = 0.0
        weighted_ter_numerator = 0.0
        ter_covered_mf_val = 0.0
        direct_mf_val = 0.0
        regular_mf_val = 0.0
        exit_load_windows: list[dict[str, Any]] = []

        for item in mf_holdings:
            clean_item = _scrub_broker_holding_dict(item, self._firewall)
            qty = max(0.0, float(clean_item.get("quantity") or clean_item.get("units") or 0.0))
            nav = max(0.0, float(clean_item.get("last_price") or clean_item.get("nav") or 0.0))
            val = float(clean_item.get("current_value_inr") or (qty * nav))
            if val <= 0:
                continue

            slug_key = str(clean_item.get("scheme_slug") or "").lower().strip()
            fund_title = str(clean_item.get("fund") or clean_item.get("scheme_name") or "").strip()
            amfi_code = str(clean_item.get("amfi_scheme_code") or "").strip()

            mf_meta = (
                self._mf_by_lookup.get(slug_key)
                or self._mf_by_lookup.get(fund_title.lower())
                or self._mf_by_lookup.get(amfi_code)
            )
            if mf_meta is None and fund_title:
                for cand in self._manifest.get("mutual_funds", []):
                    if fund_title.lower() in str(cand["title"]).lower():
                        mf_meta = cand
                        break

            resolved_slug = str((mf_meta or {}).get("entity_slug") or slug_key or "untracked-mf")
            resolved_title = str((mf_meta or {}).get("title") or fund_title or "Mutual Fund Scheme")
            ref_facts = MUTUAL_FUND_FACTS.get(resolved_slug, {})
            category = str(
                clean_item.get("category")
                or (mf_meta or {}).get("category")
                or ref_facts.get("category")
                or "Equity"
            )

            asset_bucket = _classify_mf_asset_bucket(f"{category} {resolved_title}")
            bucket_values[asset_bucket] += val
            total_mf_val += val

            plan_type = str(clean_item.get("plan_type") or "").upper().strip()
            if not plan_type:
                plan_type = "REGULAR" if "regular" in resolved_title.lower() else "DIRECT"
            if plan_type == "REGULAR":
                regular_mf_val += val
            else:
                direct_mf_val += val

            ref_ter_key = "expense_ratio_regular" if plan_type == "REGULAR" else "expense_ratio_direct"
            ter_val = (
                float(clean_item["expense_ratio_pct"])
                if clean_item.get("expense_ratio_pct") is not None
                else _parse_ter_percent(
                    str(ref_facts.get(ref_ter_key) or ref_facts.get("expense_ratio") or "")
                )
            )
            if ter_val is not None:
                weighted_ter_numerator += val * ter_val
                ter_covered_mf_val += val

            # Exit-load window calculation
            holding_days: int | None = None
            if clean_item.get("holding_days") is not None:
                holding_days = max(0, int(clean_item["holding_days"]))
            elif clean_item.get("purchase_date"):
                try:
                    p_dt = date.fromisoformat(str(clean_item["purchase_date"])[:10])
                    holding_days = max(0, (ref_date - p_dt).days)
                except ValueError:
                    holding_days = None

            exit_load_rule = str(
                clean_item.get("exit_load")
                or ref_facts.get("exit_load_summary")
                or ref_facts.get("exit_load")
                or "Refer to official Scheme Information Document (SID)."
            )
            lock_in_info = str(ref_facts.get("lock_in_period") or "")
            window_days, is_elss_lockin = _parse_exit_load_window_days(
                f"{exit_load_rule} {lock_in_info}",
                f"{category} {resolved_title}",
            )

            if holding_days is None:
                window_status = "PURCHASE_DATE_UNAVAILABLE"
                days_remaining = None
            elif is_elss_lockin:
                days_remaining = max(0, window_days - holding_days)
                window_status = (
                    "STATUTORY_ELSS_LOCK_IN_ACTIVE"
                    if days_remaining > 0
                    else "ELSS_LOCK_IN_COMPLETED"
                )
            elif window_days == 0:
                days_remaining = 0
                window_status = "EXIT_LOAD_FREE"
            else:
                days_remaining = max(0, window_days - holding_days)
                window_status = (
                    "INSIDE_EXIT_LOAD_WINDOW"
                    if days_remaining > 0
                    else "EXIT_LOAD_FREE"
                )

            exit_load_windows.append(
                {
                    "scheme_slug": resolved_slug,
                    "scheme_title": resolved_title,
                    "plan_type": plan_type,
                    "current_value_inr": round(val, 2),
                    "expense_ratio_pct": round(ter_val, 4) if ter_val is not None else None,
                    "official_exit_load_rule": exit_load_rule,
                    "holding_days": holding_days,
                    "required_window_days": window_days,
                    "days_remaining_to_free_exit": days_remaining,
                    "window_status": window_status,
                    "official_source_url": str(
                        (mf_meta or {}).get("url")
                        or "https://www.amfiindia.com/investor-corner/knowledge-center/what-are-mutual-funds-new.html"
                    ),
                }
            )

        total_portfolio = sum(bucket_values.values())
        denom = total_portfolio if total_portfolio > 0 else 1.0

        asset_allocation = {
            bucket: {
                "value_inr": round(val, 2),
                "weight_pct": round((val / denom) * 100.0, 2) if total_portfolio > 0 else 0.0,
            }
            for bucket, val in bucket_values.items()
        }

        eq_denom = total_equity_stocks_val if total_equity_stocks_val > 0 else 1.0
        sector_breakdown = [
            {
                "sector": sec,
                "value_inr": round(s_val, 2),
                "share_of_direct_equity_pct": round((s_val / eq_denom) * 100.0, 2),
                "share_of_total_portfolio_pct": round((s_val / denom) * 100.0, 2)
                if total_portfolio > 0
                else 0.0,
            }
            for sec, s_val in sorted(sector_values.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        weighted_ter = (
            round(weighted_ter_numerator / ter_covered_mf_val, 4)
            if ter_covered_mf_val > 0
            else None
        )
        mf_denom = total_mf_val if total_mf_val > 0 else 1.0
        mf_ter_summary = {
            "total_mf_value_inr": round(total_mf_val, 2),
            "weighted_average_ter_pct": weighted_ter,
            "estimated_annual_ter_cost_inr": (
                round((weighted_ter / 100.0) * ter_covered_mf_val, 2)
                if weighted_ter is not None
                else None
            ),
            "direct_plan_share_pct": round((direct_mf_val / mf_denom) * 100.0, 2)
            if total_mf_val > 0
            else 0.0,
            "regular_plan_share_pct": round((regular_mf_val / mf_denom) * 100.0, 2)
            if total_mf_val > 0
            else 0.0,
            "schemes_analyzed": len(exit_load_windows),
        }

        return PortfolioFactsReport(
            disclaimer=PORTFOLIO_FACTS_DISCLAIMER,
            session_mode=session_mode,
            zero_persistence_verified=True,
            total_portfolio_value_inr=round(total_portfolio, 2),
            asset_allocation=asset_allocation,
            equity_sector_concentration=sector_breakdown,
            mutual_fund_fee_Diagnostic=mf_ter_summary,
            exit_load_windows=exit_load_windows,
        )
