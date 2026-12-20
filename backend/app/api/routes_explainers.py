from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

from app.loops.cross_loop import CrossLoopBridge
from app.loops.weekly_loop.service import WeeklyLoopService

router = APIRouter(prefix="/api/explainers", tags=["Canonical Explainers (Tier-1 RAG)"])


def _get_cross_loop_bridge(request: Request) -> CrossLoopBridge:
    bridge: CrossLoopBridge | None = getattr(request.app.state, "cross_loop_bridge", None)
    if bridge is not None:
        return bridge

    weekly_svc: WeeklyLoopService | None = getattr(request.app.state, "weekly_loop_service", None)
    if weekly_svc is None:
        resp_svc = getattr(request.app.state, "response_loop_service", None)
        resp_mem = resp_svc.memory_store if resp_svc is not None else None
        weekly_svc = WeeklyLoopService(
            request.app.state.loop_registry,
            response_memory_store=resp_mem,
        )
        request.app.state.weekly_loop_service = weekly_svc

    request.app.state.cross_loop_bridge = weekly_svc.cross_loop_bridge
    return weekly_svc.cross_loop_bridge


@router.get("")
async def list_canonical_explainers(
    request: Request,
    status: str | None = Query(
        default=None,
        description="Optional filter by status: ACTIVE | STAGED | REJECTED | ARCHIVED",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """
    Canonical Explainers Gallery & Reuse Telemetry (`GET /api/explainers`):
      Lists active, staged, rejected, and archived Canonical Explainers with `<=6` facts-only bullets,
      2 distinct official source links, `reuse_count`, and linked `question_id`s served via Tier-1 RAG.
    """
    bridge = _get_cross_loop_bridge(request)
    return await bridge.list_explainers(
        status_filter=status,
        limit=limit,
        offset=offset,
    )
