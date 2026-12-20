from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.config import load_corpus_manifest
from app.loops.response_loop.service import ResponseLoopService
from app.security.log_sanitizer import PIILeakageException

router = APIRouter(prefix="/api/chat", tags=["Investor Chat"])


class ChatQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2500)
    record_in_queue: bool = Field(
        default=True,
        description="When True (default), persists sanitized question, topic event, and draft to Support Queue.",
    )
    escalate_to_queue: bool | None = Field(
        default=None,
        description="Optional explicit override for queue persistence from UI 'Escalate to Support Queue' button.",
    )


def _get_response_service(request: Request) -> ResponseLoopService:
    svc: ResponseLoopService | None = getattr(request.app.state, "response_loop_service", None)
    if svc is None:
        svc = ResponseLoopService(request.app.state.loop_registry)
        request.app.state.response_loop_service = svc
    return svc


@router.post("")
async def investor_chat_endpoint(
    payload: ChatQueryRequest,
    request: Request,
) -> dict[str, Any]:
    """
    Interactive Retail Investor Chat Endpoint (`POST /api/chat`):
      1. Zero-PII Firewall (`REJECT_AND_STUB` — zero raw PII logged, stored, or sent to LLMs).
      2. Orchestrator Agent (Stage 0 deterministic dictionary/policy pre-filter -> Stage 1 classifier).
      3. Dynamic Tool-Routed Agentic RAG (`CANONICAL_REUSE` | `CORPUS` | `LIVE_FETCH` | `HYBRID`).
      4. Independent Adversarial Reviewer Agent (SEBI/AMFI compliance & strict numeric entailment).
      5. Deterministic Output Validator (`<=3` sentences, 1 official citation URL, `Last updated` footer).
    """
    raw_q = payload.question.strip()
    if not raw_q:
        raise HTTPException(status_code=422, detail="Question must not be empty.")

    persist = payload.escalate_to_queue if payload.escalate_to_queue is not None else payload.record_in_queue
    service = _get_response_service(request)

    try:
        return await service.process_investor_question(
            raw_q,
            persist_to_queue=persist,
        )
    except PIILeakageException as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/entities")
async def autocomplete_entities_endpoint(
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    """
    Returns tracked Mutual Funds (30) and Stocks (30) plus the 4 supported data categories
    to power Smart Entity Autocomplete and empty-state quick prompts in `/chat`.
    """
    manifest = load_corpus_manifest()
    needle = q.strip().lower()
    entities: list[dict[str, Any]] = []

    for mf in manifest.get("mutual_funds", []):
        item = {
            "asset_type": "MUTUAL_FUND",
            "entity_slug": mf["entity_slug"],
            "title": mf["title"],
            "category": mf.get("category"),
            "amc_name": mf.get("amc_name"),
            "amfi_scheme_code": mf.get("amfi_scheme_code"),
            "milestone_1_mandatory": bool(mf.get("milestone_1_mandatory")),
            "aliases": mf.get("aliases", []),
        }
        haystack = f"{item['entity_slug']} {item['title']} {' '.join(item['aliases'])}".lower()
        if not needle or needle in haystack:
            entities.append(item)

    for stk in manifest.get("stocks", []):
        item = {
            "asset_type": "STOCK",
            "entity_slug": stk["entity_slug"],
            "title": stk["title"],
            "ticker_nse": stk.get("ticker_nse"),
            "bse_code": stk.get("bse_code"),
            "isin": stk.get("isin"),
            "sector": stk.get("sector"),
            "aliases": stk.get("aliases", []),
        }
        haystack = (
            f"{item['entity_slug']} {item['title']} {item['ticker_nse']} "
            f"{item['isin']} {' '.join(item['aliases'])}"
        ).lower()
        if not needle or needle in haystack:
            entities.append(item)

    return {
        "entities": entities[:limit],
        "total_matched": len(entities),
        "supported_data_categories": manifest.get("supported_data_categories", []),
    }
