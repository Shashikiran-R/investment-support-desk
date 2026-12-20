from __future__ import annotations

from typing import Any
import uuid

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.loops.response_loop.service import (
    DraftNotFoundError,
    DraftVersionConflictError,
    ResponseLoopService,
)
from app.rag.validators import (
    CitationValidationError,
    OutputValidationError,
    SentenceBudgetError,
)
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PII_REFUSAL_TEMPLATE

router = APIRouter(prefix="/api", tags=["Support Queue & Drafts"])


class QuestionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2500)


class DraftPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_text: str = Field(min_length=1, max_length=2500)
    expected_version: int = Field(ge=1)
    citation_url: str | None = Field(default=None, max_length=500)
    editor_id: str = Field(default="support_operator", min_length=1, max_length=120)


class DraftStatusActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    reviewer_id: str = Field(default="support_operator", min_length=1, max_length=120)


def _get_response_service(request: Request) -> ResponseLoopService:
    svc: ResponseLoopService | None = getattr(request.app.state, "response_loop_service", None)
    if svc is None:
        svc = ResponseLoopService(request.app.state.loop_registry)
        request.app.state.response_loop_service = svc
    return svc


@router.post("/questions", status_code=status.HTTP_201_CREATED)
async def submit_question_to_queue(
    payload: QuestionCreateRequest,
    request: Request,
) -> dict[str, Any]:
    """
    Queue Ingestion Endpoint (`POST /api/questions`):
      Runs Zero-PII check -> Multi-Agent Response Loop -> persists `InvestorQuestion`,
      `QuestionTopicEvent`, and `ReplyDraft` (`PENDING_REVIEW`) in the Support Queue.
    """
    raw_q = payload.question.strip()
    if not raw_q:
        raise HTTPException(status_code=422, detail="Question must not be empty.")

    service = _get_response_service(request)
    result = await service.process_investor_question(raw_q, persist_to_queue=True)
    draft_uuid = uuid.UUID(str(result["draft_id"]))
    return await service.get_draft_detail(draft_uuid)


@router.get("/queue")
async def list_support_queue(
    request: Request,
    filter: str | None = Query(  # noqa: A002 - matches REST query parameter spec
        default=None,
        description="Preset queue tab: all | pending | flagged | canonical_reuse | live_fetch | approved | rejected",
    ),
    status_filter: str | None = Query(
        default=None,
        alias="status",
        description="Filter by exact status: PENDING_REVIEW | APPROVED | REJECTED",
    ),
    retrieval_mode: str | None = Query(
        default=None,
        description="Filter by retrieval_mode: CANONICAL_REUSE | CORPUS | LIVE_FETCH | HYBRID | REFUSAL | FALLBACK | PII_BLOCKED",
    ),
    flagged_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """
    Filterable Support Operator Queue Listing (`GET /api/queue`) with rolling 7-day
    topic frequency badges (`topic_question_count_7d`, `is_faq_spike`, `is_emerging_spike`).
    """
    service = _get_response_service(request)
    return await service.list_queue(
        preset_filter=filter,
        status=status_filter,
        retrieval_mode=retrieval_mode,
        flagged_only=flagged_only,
        limit=limit,
        offset=offset,
    )


@router.get("/drafts/{draft_id}")
async def get_single_draft(
    draft_id: uuid.UUID,
    request: Request,
) -> dict[str, Any]:
    """Returns a single queue draft alongside its immutable `revisions` audit history."""
    service = _get_response_service(request)
    try:
        return await service.get_draft_detail(draft_id)
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/drafts/{draft_id}")
async def edit_single_draft(
    draft_id: uuid.UUID,
    payload: DraftPatchRequest,
    request: Request,
) -> dict[str, Any]:
    """
    Isolated Single-Row Human Edit (`PATCH /api/drafts/{draft_id}`):
      - Requires optimistic concurrency token (`expected_version`).
      - Re-validates edited draft (`1 <= sentences <= 3`, exact 1 allowlisted URL, Zero-PII).
      - Mutates ONLY `reply_drafts` where `id == draft_id` and records diff in `draft_revisions`.
    """
    firewall = request.app.state.loop_registry.services.pii_firewall
    for candidate_field in (payload.draft_text, payload.editor_id, payload.citation_url or ""):
        scan = firewall.reject_or_pass(candidate_field)
        if scan.contains_pii:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": PII_REFUSAL_TEMPLATE,
                    "pii_blocked": True,
                    "detected_categories": [c.value for c in scan.detected_categories],
                },
            )

    service = _get_response_service(request)
    try:
        return await service.edit_draft_isolated(
            draft_id,
            new_draft_text=payload.draft_text,
            expected_version=payload.expected_version,
            editor_id=payload.editor_id,
            new_citation_url=payload.citation_url,
        )
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DraftVersionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (SentenceBudgetError, CitationValidationError, OutputValidationError, PIILeakageException) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/drafts/{draft_id}/approve")
async def approve_single_draft(
    draft_id: uuid.UUID,
    request: Request,
    payload: DraftStatusActionRequest | None = None,
) -> dict[str, Any]:
    """
    Strictly Single-Row Draft Approval (`POST /api/drafts/{draft_id}/approve`):
      Transitions ONLY `draft_id` to `APPROVED` with zero side effects on other queue items.
    """
    service = _get_response_service(request)
    expected_ver = payload.expected_version if payload is not None else None
    try:
        return await service.set_draft_status_isolated(
            draft_id,
            new_status="APPROVED",
            expected_version=expected_ver,
        )
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DraftVersionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/drafts/{draft_id}/reject")
async def reject_single_draft(
    draft_id: uuid.UUID,
    request: Request,
    payload: DraftStatusActionRequest | None = None,
) -> dict[str, Any]:
    """
    Strictly Single-Row Draft Rejection (`POST /api/drafts/{draft_id}/reject`):
      Transitions ONLY `draft_id` to `REJECTED` with zero side effects on other queue items.
    """
    service = _get_response_service(request)
    expected_ver = payload.expected_version if payload is not None else None
    try:
        return await service.set_draft_status_isolated(
            draft_id,
            new_status="REJECTED",
            expected_version=expected_ver,
        )
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DraftVersionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
