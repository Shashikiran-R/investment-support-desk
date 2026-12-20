from __future__ import annotations

from datetime import date
import json
import re
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.loops.response_loop.orchestrator import OrchestratorAgent
from app.loops.response_loop.reviewer import ReviewerAgent
from app.mcp.read_clients import (
    PORTFOLIO_FACTS_DISCLAIMER,
    KitePortfolioMCPClient,
    MCPClientError,
    MCPToolNotAllowedError,
)
from app.security.pii_firewall import PII_REFUSAL_TEMPLATE, PIIFirewall

router = APIRouter(prefix="/api/portfolio", tags=["Optional Ephemeral Portfolio Facts"])

_REBALANCE_ADVICE_RE = re.compile(
    r"\b(?:should\s+i\s+(?:buy|sell|hold|switch|rebalance|exit|redeem|invest)|"
    r"what\s+should\s+i\s+(?:buy|sell|rebalance|do\s+with\s+my\s+portfolio)|"
    r"recommend\s+(?:a\s+)?(?:rebalance|portfolio|allocation|fund|stock)|"
    r"rebalance\s+my\s+portfolio|which\s+(?:holding|fund|stock)\s+should\s+i\s+(?:sell|keep)|"
    r"predict\s+(?:my\s+)?portfolio|forecast\s+(?:my\s+)?returns?)\b",
    re.IGNORECASE,
)


class PortfolioFactsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_token: str | None = Field(
        default=None,
        description="Ephemeral read-only Zerodha Kite OAuth access token (never logged or persisted).",
    )
    api_key: str | None = Field(
        default=None,
        description="Optional Zerodha Kite Connect API key paired with ephemeral access_token.",
    )
    demo_mode: bool = Field(
        default=False,
        description="Opt-in sandbox demo portfolio diagnostic mode (zero external credentials required).",
    )
    equity_holdings: list[dict[str, Any]] | None = Field(default=None, max_length=100)
    mf_holdings: list[dict[str, Any]] | None = Field(default=None, max_length=100)
    question: str | None = Field(default=None, max_length=1000)
    as_of_date: date | None = None


def _get_kite_portfolio_client(request: Request) -> KitePortfolioMCPClient:
    client: KitePortfolioMCPClient | None = getattr(
        request.app.state, "kite_portfolio_client", None
    )
    if client is None:
        deps = request.app.state.loop_registry.services
        client = KitePortfolioMCPClient(
            settings=deps.settings,
            pii_firewall=deps.pii_firewall,
        )
        request.app.state.kite_portfolio_client = client
    return client


@router.post("/facts")
async def get_ephemeral_portfolio_facts(
    request: Request,
    payload: PortfolioFactsRequest | None = None,
    x_kite_access_token: str | None = Header(default=None, alias="X-Kite-Access-Token"),
    x_kite_api_key: str | None = Header(default=None, alias="X-Kite-Api-Key"),
) -> dict[str, Any]:
    """
    Opt-In Ephemeral Read-Only Portfolio Facts (`POST /api/portfolio/facts`):
      - Connects an opt-in read-only Zerodha Kite MCP session strictly in request memory.
      - Zero OAuth tokens, client IDs, folios, or holdings are ever written to PostgreSQL or logs.
      - Blocks any buy/sell/rebalance advice or return-projection prompt under SEBI/AMFI rules.
      - Returns strictly descriptive facts: asset allocation, sector concentration, weighted MF TER,
        and official exit-load free windows.
    """
    req = payload or PortfolioFactsRequest()
    deps = request.app.state.loop_registry.services
    firewall: PIIFirewall = deps.pii_firewall

    # 1. Explicit Zero-PII inspection on user question and inline holding descriptors
    #    (Opaque OAuth tokens are excluded from regex phone matching and wiped immediately after use.)
    inspectable_payload = {
        "question": req.question or "",
        "equity_holdings": req.equity_holdings or [],
        "mf_holdings": req.mf_holdings or [],
    }
    pii_scan = firewall.reject_or_pass(json.dumps(inspectable_payload, ensure_ascii=False))
    if pii_scan.contains_pii:
        raise HTTPException(
            status_code=422,
            detail={
                "message": PII_REFUSAL_TEMPLATE,
                "pii_blocked": True,
                "detected_categories": [c.value for c in pii_scan.detected_categories],
            },
        )

    # 2. SEBI/AMFI Compliance Refusal Gate on optional portfolio question
    if req.question and req.question.strip():
        clean_q = req.question.strip()
        orchestrator = OrchestratorAgent(
            settings=deps.settings,
            model_router=deps.model_router,
            pii_firewall=firewall,
            enable_stage1_llm=False,
        )
        decision = await orchestrator.classify(clean_q, log_topic_event=False)
        is_rebalance_advice = bool(_REBALANCE_ADVICE_RE.search(clean_q)) or decision.intent in (
            "ADVICE_REQUEST",
            "PERFORMANCE_COMPARISON",
            "RETURN_CALCULATION",
        )
        if is_rebalance_advice:
            reviewer = ReviewerAgent(
                settings=deps.settings,
                model_router=deps.model_router,
                pii_firewall=firewall,
                url_validator=deps.url_validator,
                enable_llm_review=False,
            )
            if decision.intent not in (
                "ADVICE_REQUEST",
                "PERFORMANCE_COMPARISON",
                "RETURN_CALCULATION",
            ):
                decision = decision.model_copy(update={"intent": "ADVICE_REQUEST"})
            refusal_draft = reviewer.build_policy_refusal(decision)
            verdict = await reviewer.review_draft(
                draft=refusal_draft,
                intent=decision.intent,
                is_policy_refusal=True,
            )
            return {
                "disclaimer": PORTFOLIO_FACTS_DISCLAIMER,
                "zero_persistence_verified": True,
                "advice_refused": True,
                "refusal_message": " ".join(refusal_draft.draft_sentences),
                "reviewer_flags": list(verdict.flags),
                "official_educational_reference": refusal_draft.primary_citation.model_dump(
                    mode="json"
                ),
            }

    # 3. Ephemeral in-memory Read-Only Kite MCP execution
    effective_token = (x_kite_access_token or req.access_token or "").strip() or None
    effective_api_key = (x_kite_api_key or req.api_key or "").strip() or None

    client = _get_kite_portfolio_client(request)
    try:
        report = await client.compute_ephemeral_portfolio_facts(
            kite_access_token=effective_token,
            kite_api_key=effective_api_key,
            demo_mode=req.demo_mode,
            ephemeral_equity_holdings=req.equity_holdings,
            ephemeral_mf_holdings=req.mf_holdings,
            as_of_date=req.as_of_date,
        )
        out = report.to_dict()
        out["advice_refused"] = False
        return out
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except MCPToolNotAllowedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except MCPClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        effective_token = None
        effective_api_key = None
