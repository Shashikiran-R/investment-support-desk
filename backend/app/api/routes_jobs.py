"""Phase 6 - Authenticated scheduler webhook triggers & job run observability."""

from __future__ import annotations

from datetime import UTC, datetime
import hmac
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.scheduler.jobs import (
    JOB_SPECS,
    SIGNATURE_MAX_SKEW,
    ScheduledJobRunner,
    UnknownJobError,
    build_job_runner_from_app_state,
    compute_webhook_signature,
)

router = APIRouter(tags=["Scheduler"])

_ALLOWED_PARAM_KEYS = frozenset(
    {"allow_sample_fallback", "fetch_live", "offline", "window_days", "write_report", "min_pass_rate"}
)


def get_job_runner(request: Request) -> ScheduledJobRunner:
    state = request.app.state
    runner = getattr(state, "job_runner", None)
    if runner is None:
        runner = build_job_runner_from_app_state(state)
        state.job_runner = runner
    return runner


def _verify_hmac(request: Request, job_name: str, body: bytes) -> None:
    settings = request.app.state.shared_services.settings
    secret = settings.scheduler_webhook_hmac_secret
    if not secret or secret.startswith("replace-with") and settings.app_env == "production":
        raise HTTPException(status_code=503, detail="Scheduler webhook secret not configured.")

    timestamp = request.headers.get("X-ISD-Timestamp", "")
    signature = request.headers.get("X-ISD-Signature", "")
    if not timestamp or not signature:
        raise HTTPException(status_code=401, detail="Missing scheduler signature headers.")
    try:
        sent_at = datetime.fromtimestamp(int(timestamp), tz=UTC)
    except (ValueError, OverflowError, OSError):
        raise HTTPException(status_code=401, detail="Invalid signature timestamp.") from None
    if abs(datetime.now(UTC) - sent_at) > SIGNATURE_MAX_SKEW:
        raise HTTPException(status_code=401, detail="Signature timestamp outside allowed skew.")

    expected = compute_webhook_signature(secret, timestamp, job_name, body)
    if not hmac.compare_digest(expected, signature.strip()):
        raise HTTPException(status_code=401, detail="Invalid scheduler signature.")


@router.post("/api/internal/jobs/{job_name}")
async def trigger_job(job_name: str, request: Request) -> dict[str, Any]:
    if job_name not in JOB_SPECS:
        raise HTTPException(status_code=404, detail=f"Unknown job '{job_name}'.")
    body = await request.body()
    _verify_hmac(request, job_name, body)

    payload: dict[str, Any] = {}
    if body:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            raise HTTPException(status_code=422, detail="Body must be JSON.") from None
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="Body must be a JSON object.")

    idempotency_key = payload.get("idempotency_key") or request.headers.get("Idempotency-Key")
    trigger_source = str(payload.get("trigger_source") or "WEBHOOK").upper()[:32]
    params = {k: v for k, v in (payload.get("params") or {}).items() if k in _ALLOWED_PARAM_KEYS}

    runner = get_job_runner(request)
    try:
        result = await runner.trigger(
            job_name,
            idempotency_key=str(idempotency_key) if idempotency_key else None,
            trigger_source=trigger_source,
            params=params,
        )
    except UnknownJobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return result.to_dict()


@router.get("/api/jobs")
async def list_jobs(request: Request) -> dict[str, Any]:
    return {"jobs": get_job_runner(request).describe_jobs()}


@router.get("/api/jobs/runs")
async def list_job_runs(request: Request, job_name: str | None = None, limit: int = 50) -> dict[str, Any]:
    if job_name and job_name not in JOB_SPECS:
        raise HTTPException(status_code=404, detail=f"Unknown job '{job_name}'.")
    runs = await get_job_runner(request).store.list_runs(job_name=job_name, limit=max(1, min(limit, 200)))
    return {"items": [r.to_dict() for r in runs]}
