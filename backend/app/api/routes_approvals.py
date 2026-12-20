from __future__ import annotations

from typing import Any
import uuid

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.mcp.approval_guard import (
    ApprovalActionNotFoundError,
    ApprovalPayloadValidationError,
    ApprovalReplayBlockedError,
    ApprovalTamperBlockedError,
    ApprovalVersionConflictError,
    InvalidApprovalStateTransitionError,
    MCPExecutionGuard,
)
from app.mcp.dispatcher import (
    MCPDispatchExecutionError,
    MCPDispatcher,
    UnauthorizedMCPTargetError,
)
from app.mcp.read_clients import MCPToolNotAllowedError
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PII_REFUSAL_TEMPLATE

router = APIRouter(prefix="/api/approvals", tags=["Approval Gate & MCP Governance"])


class ApprovalEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payload_json: dict[str, Any]
    expected_version: int = Field(ge=1)
    editor_id: str = Field(default="support_operator", min_length=1, max_length=120)


class ApprovalApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    expected_payload_sha256: str = Field(min_length=64, max_length=64)
    reviewer_id: str = Field(default="support_operator", min_length=1, max_length=120)


class ApprovalRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    reviewer_id: str = Field(default="support_operator", min_length=1, max_length=120)


def _get_mcp_dispatcher(request: Request) -> MCPDispatcher:
    dispatcher: MCPDispatcher | None = getattr(request.app.state, "mcp_dispatcher", None)
    if dispatcher is not None:
        return dispatcher

    registry = request.app.state.loop_registry
    deps = registry.services
    weekly_svc = getattr(request.app.state, "weekly_loop_service", None)
    weekly_mem = weekly_svc.memory_store if weekly_svc is not None else None
    bridge = getattr(request.app.state, "cross_loop_bridge", None) or (
        weekly_svc.cross_loop_bridge if weekly_svc is not None else None
    )

    guard = MCPExecutionGuard(
        settings=deps.settings,
        pii_firewall=deps.pii_firewall,
        url_validator=deps.url_validator,
        session_factory=deps.session_factory,
        weekly_memory_store=weekly_mem,
    )
    dispatcher = MCPDispatcher(
        approval_guard=guard,
        event_bus=deps.event_bus,
        settings=deps.settings,
        cross_loop_bridge=bridge,
        weekly_memory_store=weekly_mem,
        pii_firewall=deps.pii_firewall,
        session_factory=deps.session_factory,
    )
    request.app.state.approval_guard = guard
    request.app.state.mcp_dispatcher = dispatcher
    return dispatcher


def _get_approval_guard(request: Request) -> MCPExecutionGuard:
    return _get_mcp_dispatcher(request).approval_guard


@router.get("")
async def list_pending_and_audited_approvals(
    request: Request,
    status: str | None = Query(
        default=None,
        description="Filter by status: pending | STAGED | EDITED | APPROVED | EXECUTING | EXECUTED | FAILED | REJECTED",
    ),
    action_type: str | None = Query(
        default=None,
        description="Filter by action_type: APPEND_PULSE_GDOC | DRAFT_PULSE_GMAIL | APPEND_EXPLAINER_GDOC | PUBLISH_CANONICAL_EXPLAINER",
    ),
    weekly_run_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """
    Lists all staged, edited, executed, failed, or rejected MCP actions with exact target
    destinations, rendered payload previews, SHA-256 digests, external resource IDs, and
    the immutable `audit_history` trail (`GET /api/approvals`).
    """
    guard = _get_approval_guard(request)
    return await guard.list_actions(
        status_filter=status,
        action_type_filter=action_type,
        weekly_run_id=weekly_run_id,
        limit=limit,
        offset=offset,
    )


@router.get("/mcp-status")
async def get_mcp_connector_status(request: Request) -> dict[str, Any]:
    """Returns verified allowlisted tools and sandbox/OAuth mode for Write-MCP connectors."""
    dispatcher = _get_mcp_dispatcher(request)
    return await dispatcher.inspect_write_servers()


@router.get("/{action_id}")
async def get_single_approval_action(
    action_id: uuid.UUID,
    request: Request,
) -> dict[str, Any]:
    """Returns a single pre-flight / executed MCP action manifest and its audit trail."""
    guard = _get_approval_guard(request)
    try:
        record = await guard.get_action(action_id)
        return record.to_dict()
    except ApprovalActionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{action_id}")
async def edit_staged_approval_payload(
    action_id: uuid.UUID,
    payload: ApprovalEditRequest,
    request: Request,
) -> dict[str, Any]:
    """
    Isolated Single-Action Payload Edit (`PATCH /api/approvals/{action_id}`):
      - Requires optimistic concurrency token (`expected_version`).
      - Re-validates hard brevity caps (`<=250` pulse words, `<=6` explainer bullets, 2 official links),
        destination allowlists, SEBI/AMFI compliance, and Zero-PII.
      - Recomputes `payload_sha256`, increments `version`, sets `status = 'EDITED'`, and mutates
        ONLY `action_id` with zero side effects on sibling actions.
    """
    guard = _get_approval_guard(request)
    try:
        updated = await guard.edit_action(
            action_id,
            new_payload_json=payload.payload_json,
            expected_version=payload.expected_version,
            editor_id=payload.editor_id,
        )
        return updated.to_dict()
    except ApprovalActionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (
        ApprovalVersionConflictError,
        InvalidApprovalStateTransitionError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PIILeakageException as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": PII_REFUSAL_TEMPLATE,
                "pii_blocked": True,
                "reason": str(exc),
            },
        ) from exc
    except ApprovalPayloadValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{action_id}/approve")
async def approve_and_execute_single_mcp_action(
    action_id: uuid.UUID,
    payload: ApprovalApproveRequest,
    request: Request,
) -> dict[str, Any]:
    """
    Atomic Cryptographic Single-Action Approval & MCP Dispatch (`POST /api/approvals/{action_id}/approve`):
      - Locks strictly `action_id` (`SERIALIZABLE` / `SELECT ... FOR UPDATE`).
      - Verifies `expected_version` and `expected_payload_sha256 == sha256(payload_json)`.
      - Blocks consumed-token replays (`REPLAY_BLOCKED`) and post-staging tampering (`TAMPER_BLOCKED`).
      - Executes ONLY the single allowlisted MCP action (Google Docs append, Gmail draft creation,
        or Tier-1 Canonical Explainer promotion via `EventBus`), leaving all sibling actions untouched.
    """
    dispatcher = _get_mcp_dispatcher(request)
    try:
        executed = await dispatcher.approve_and_dispatch(
            action_id,
            expected_version=payload.expected_version,
            expected_payload_sha256=payload.expected_payload_sha256,
            reviewer_id=payload.reviewer_id,
        )
        return executed.to_dict()
    except ApprovalActionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (
        ApprovalTamperBlockedError,
        ApprovalReplayBlockedError,
        ApprovalVersionConflictError,
        InvalidApprovalStateTransitionError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (UnauthorizedMCPTargetError, MCPToolNotAllowedError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PIILeakageException as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": PII_REFUSAL_TEMPLATE,
                "pii_blocked": True,
                "reason": str(exc),
            },
        ) from exc
    except MCPDispatchExecutionError as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "message": str(exc),
                "action": exc.failed_record.to_dict(),
            },
        ) from exc


@router.post("/{action_id}/reject")
async def reject_single_mcp_action(
    action_id: uuid.UUID,
    request: Request,
    payload: ApprovalRejectRequest | None = None,
) -> dict[str, Any]:
    """
    Isolated Single-Action Rejection (`POST /api/approvals/{action_id}/reject`):
      Transitions strictly `action_id` to `REJECTED` with zero external calls and zero sibling mutations.
    """
    guard = _get_approval_guard(request)
    req = payload or ApprovalRejectRequest()
    try:
        rejected = await guard.reject_action(
            action_id,
            expected_version=req.expected_version,
            reviewer_id=req.reviewer_id,
        )
        return rejected.to_dict()
    except ApprovalActionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (
        ApprovalReplayBlockedError,
        ApprovalVersionConflictError,
        InvalidApprovalStateTransitionError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PIILeakageException as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": PII_REFUSAL_TEMPLATE,
                "pii_blocked": True,
                "reason": str(exc),
            },
        ) from exc
