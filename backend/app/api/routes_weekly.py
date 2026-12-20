from __future__ import annotations

import asyncio
from datetime import date
from email.parser import BytesParser
from email.policy import default as default_email_policy
from typing import Any
import uuid

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.loops.weekly_loop.ingestion import CSVSchemaValidationError, fetch_live_play_store_csv
from app.loops.weekly_loop.pulse_generator import PulseValidationError
from app.loops.weekly_loop.service import (
    NoReviewsAvailableError,
    ThemeNotFoundError,
    WeeklyLoopService,
    WeeklyRunNotFoundError,
)
from app.security.log_sanitizer import PIILeakageException

router = APIRouter(prefix="/api/weekly", tags=["Weekly Intelligence Loop"])


class CSVUploadJSONRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    csv_content: str = Field(min_length=1)
    filename: str | None = Field(default=None, max_length=255)


class WeeklyRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    week_start: date | None = None
    week_end: date | None = None
    window_days: int = Field(default=7, ge=1, le=90)
    trigger_type: str = Field(default="MANUAL")
    allow_sample_fallback: bool = Field(
        default=True,
        description="When True (default), seeds realistic sample Play Store reviews if database is empty.",
    )


def _get_weekly_service(request: Request) -> WeeklyLoopService:
    svc: WeeklyLoopService | None = getattr(request.app.state, "weekly_loop_service", None)
    if svc is None:
        resp_svc = getattr(request.app.state, "response_loop_service", None)
        resp_mem = resp_svc.memory_store if resp_svc is not None else None
        svc = WeeklyLoopService(
            request.app.state.loop_registry,
            response_memory_store=resp_mem,
        )
        request.app.state.weekly_loop_service = svc
    return svc


def _extract_multipart_csv_bytes(content_type_header: str, raw_body: bytes) -> bytes:
    """
    RFC-2046 multipart/form-data extractor using Python's built-in `email.parser.BytesParser`,
    avoiding hard dependency on `python-multipart` while supporting standard file uploads.
    """
    envelope = (
        f"Content-Type: {content_type_header}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
        + raw_body
    )
    msg = BytesParser(policy=default_email_policy).parsebytes(envelope)
    if not msg.is_multipart():
        return raw_body

    for part in msg.iter_parts():
        disp = part.get_content_disposition()
        param_name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        if disp == "form-data" and (
            filename is not None or param_name in ("file", "csv", "csv_file", "csv_content")
        ):
            payload = part.get_payload(decode=True)
            if payload:
                return payload

    raise CSVSchemaValidationError(
        "No CSV file part found in multipart/form-data request (expected form field 'file')."
    )


async def _read_uploaded_csv_payload(request: Request) -> bytes:
    content_type = (request.headers.get("content-type") or "").strip()
    ct_lower = content_type.lower()

    if "application/json" in ct_lower:
        try:
            json_data = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=422, detail="Invalid JSON payload.") from exc
        parsed = CSVUploadJSONRequest.model_validate(json_data)
        return parsed.csv_content.encode("utf-8")

    raw_body = await request.body()
    if not raw_body:
        raise HTTPException(status_code=422, detail="Uploaded CSV payload cannot be empty.")

    if "multipart/form-data" in ct_lower:
        return _extract_multipart_csv_bytes(content_type, raw_body)

    return raw_body


@router.post("/upload-csv", status_code=status.HTTP_201_CREATED)
async def upload_play_store_csv(request: Request) -> dict[str, Any]:
    """
    Play Store Reviews CSV Upload & Scrubber (`POST /api/weekly/upload-csv`):
      - Accepts `multipart/form-data` (`file`), `text/csv`, or JSON (`{"csv_content": "..."}`).
      - Validates required schema (`review_id`, `rating`, `review_date`, `review_text`, `app_version`).
      - Drops `author`, `username`, `email`, and extra columns immediately in memory.
      - Runs `PIIFirewall.scrub()` (`SCRUB_INLINE`), deduplicates via `external_review_hash`,
        and persists ONLY `text_scrubbed`.
    """
    service = _get_weekly_service(request)
    try:
        csv_bytes = await _read_uploaded_csv_payload(request)
        return await service.upload_reviews_csv(csv_bytes)
    except CSVSchemaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PIILeakageException as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class ScrapePlayStoreRequest(BaseModel):
    app_id: str = Field(default="com.nextbillion.groww", min_length=3, max_length=128)
    days: int = Field(default=28, ge=1, le=90)
    max_reviews: int = Field(default=200, ge=10, le=500)


@router.post("/scrape-play-store", status_code=status.HTTP_201_CREATED)
async def scrape_play_store_reviews(
    request: Request,
    payload: ScrapePlayStoreRequest | None = None,
) -> dict[str, Any]:
    """
    Live Google Play Store Review Scraper (`POST /api/weekly/scrape-play-store`):
      - Scrapes recent reviews for `com.nextbillion.groww` (last 4 weeks / 28 days by default).
      - Discards author/username metadata, runs `PIIFirewall.scrub()` (`SCRUB_INLINE`),
        deduplicates via `external_review_hash`, and persists ONLY `text_scrubbed`.
    """
    req = payload or ScrapePlayStoreRequest()
    service = _get_weekly_service(request)
    try:
        csv_text, scraped_count = await asyncio.to_thread(
            fetch_live_play_store_csv,
            app_id=req.app_id,
            days=req.days,
            max_reviews=req.max_reviews,
        )
        if scraped_count == 0:
            return {
                "app_id": req.app_id,
                "days": req.days,
                "scraped_count": 0,
                "ingested_count": 0,
                "inserted_count": 0,
                "duplicate_skipped_count": 0,
                "pii_redacted_reviews": 0,
                "message": "No new Play Store reviews found in the requested window.",
            }
        result = await service.upload_reviews_csv(csv_text.encode("utf-8"))
        result["app_id"] = req.app_id
        result["days"] = req.days
        result["scraped_count"] = scraped_count
        return result
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Play Store scrape failed for {req.app_id}: {exc}",
        ) from exc


@router.post("/run")
async def run_autonomous_weekly_loop(
    request: Request,
    payload: WeeklyRunRequest | None = None,
) -> dict[str, Any]:
    """
    Autonomous End-to-End Weekly Loop Trigger (`POST /api/weekly/run`):
      Executes constrained clustering (`<=5` themes, Top 3) -> Cross-Loop `>=5x/week` spike merge ->
      Weekly Pulse (`<=250` words, 3 verbatim quotes, 3 actions) -> Canonical Explainer (`<=6` bullets,
      2 official links, Reviewer compliance pass) -> stages 4 atomic `STAGED` actions with SHA-256
      digests and terminates strictly at `AWAITING_APPROVAL`.
    """
    req = payload or WeeklyRunRequest()
    service = _get_weekly_service(request)
    try:
        return await service.run_weekly_loop(
            week_start=req.week_start,
            week_end=req.week_end,
            window_days=req.window_days,
            trigger_type=req.trigger_type,
            allow_sample_fallback=req.allow_sample_fallback,
        )
    except (NoReviewsAvailableError, PulseValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PIILeakageException as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class ScrapePlayStoreRequest(BaseModel):
    app_id: str = Field(default="com.nextbillion.groww", min_length=3, max_length=128)
    days: int = Field(default=28, ge=1, le=90)
    max_reviews: int = Field(default=200, ge=10, le=500)


@router.post("/scrape-play-store", status_code=status.HTTP_201_CREATED)
async def scrape_play_store_reviews(
    request: Request,
    payload: ScrapePlayStoreRequest | None = None,
) -> dict[str, Any]:
    """
    Live Google Play Store Review Scraper (`POST /api/weekly/scrape-play-store`):
      - Scrapes recent reviews for `com.nextbillion.groww` (last 4 weeks / 28 days by default).
      - Discards author/username metadata, runs `PIIFirewall.scrub()` (`SCRUB_INLINE`),
        deduplicates via `external_review_hash`, and persists ONLY `text_scrubbed`.
    """
    req = payload or ScrapePlayStoreRequest()
    service = _get_weekly_service(request)
    try:
        csv_text, scraped_count = await asyncio.to_thread(
            fetch_live_play_store_csv,
            app_id=req.app_id,
            days=req.days,
            max_reviews=req.max_reviews,
        )
        if scraped_count == 0:
            return {
                "app_id": req.app_id,
                "days": req.days,
                "scraped_count": 0,
                "ingested_count": 0,
                "inserted_count": 0,
                "duplicate_skipped_count": 0,
                "pii_redacted_reviews": 0,
                "message": "No new Play Store reviews found in the requested window.",
            }
        result = await service.upload_reviews_csv(csv_text.encode("utf-8"))
        result["app_id"] = req.app_id
        result["days"] = req.days
        result["scraped_count"] = scraped_count
        return result
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Play Store scrape failed for {req.app_id}: {exc}",
        ) from exc


@router.get("/pulses/latest")
async def get_latest_weekly_pulse(request: Request) -> dict[str, Any]:
    """
    Returns the latest Weekly Pulse, Top 3 themes, exact review counts, verbatim quotes with
    `review_id` traces, 3 action ideas, surfaced `>=5x/week` FAQ spikes, staged Canonical Explainer,
    and the 4 staged Approval Gate action manifests.
    """
    service = _get_weekly_service(request)
    try:
        return await service.get_latest_pulse()
    except WeeklyRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/themes/{theme_id}/reviews")
async def get_traced_reviews_for_theme(
    theme_id: uuid.UUID,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """
    Theme-to-Review Traceability Endpoint (`GET /api/weekly/themes/{theme_id}/reviews`):
      Returns paginated PII-scrubbed Play Store reviews linked to `theme_id` via `theme_review_links`.
    """
    service = _get_weekly_service(request)
    try:
        return await service.get_theme_reviews(theme_id, limit=limit, offset=offset)
    except ThemeNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
