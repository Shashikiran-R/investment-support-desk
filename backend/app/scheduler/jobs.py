"""
Phase 6 - Multi-Scheduler Automation Suite.

Five idempotent, observable scheduled jobs shared by every trigger surface:
  * Local dev: APScheduler (`ENABLE_LOCAL_SCHEDULER=true`).
  * Cloud (free tier): GitHub Actions cron -> HMAC-signed `POST /api/internal/jobs/{job_name}`.
  * Manual / CI: same webhook (e.g. PR CI eval regression with an explicit idempotency key).

Every run is recorded in `scheduled_job_runs` (status, summary_metrics, started_at, completed_at),
with an in-memory fallback mirror when PostgreSQL is unavailable (unit tests / offline dev).
Idempotency is enforced through the UNIQUE `scheduled_job_runs.idempotency_key`
(e.g. `weekly_pulse::2026-W50`): a duplicate trigger for a key that is RUNNING or SUCCEEDED
returns `SKIPPED_IDEMPOTENT` without re-executing; a FAILED key may be atomically re-claimed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import importlib
import json
import logging
from pathlib import Path
import time
from typing import Any
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger("isd.scheduler")

IST = ZoneInfo("Asia/Kolkata")

STATUS_RUNNING = "RUNNING"
STATUS_SUCCEEDED = "SUCCEEDED"
STATUS_FAILED = "FAILED"
STATUS_SKIPPED = "SKIPPED_IDEMPOTENT"


class UnknownJobError(LookupError):
    """Raised when a trigger references a job not present in the registry."""


# ==============================================================================
# Job Specifications (cron expressions are evaluated in IST)
# ==============================================================================
def _iso_week_key(moment: datetime) -> str:
    year, week, _ = moment.isocalendar()
    return f"{year}-W{week:02d}"


def _day_key(moment: datetime) -> str:
    return moment.date().isoformat()


def _six_hour_bucket_key(moment: datetime) -> str:
    bucket = (moment.hour // 6) * 6
    return f"{moment.date().isoformat()}T{bucket:02d}"


@dataclass(frozen=True, slots=True)
class JobSpec:
    name: str
    cron: str
    key_prefix: str
    period_key: Callable[[datetime], str]
    description: str

    def build_idempotency_key(self, moment: datetime | None = None) -> str:
        local = (moment or datetime.now(UTC)).astimezone(IST)
        return f"{self.key_prefix}::{self.period_key(local)}"


JOB_SPECS: dict[str, JobSpec] = {
    spec.name: spec
    for spec in (
        JobSpec(
            name="weekly_pulse_pipeline",
            cron="0 8 * * 1",
            key_prefix="weekly_pulse",
            period_key=_iso_week_key,
            description="Runs the autonomous Weekly Loop up to the HITL Approval Gate.",
        ),
        JobSpec(
            name="daily_amfi_nav_sync",
            cron="30 22 * * 1-5",
            key_prefix="amfi_nav_sync",
            period_key=_day_key,
            description="Downloads AMFI NAVAll.txt and refreshes live_quote_cache for tracked MFs.",
        ),
        JobSpec(
            name="weekly_corpus_freshness",
            cron="0 3 * * 0",
            key_prefix="corpus_freshness",
            period_key=_iso_week_key,
            description="Re-crawls official URLs, diffs SHA-256, re-chunks changes, flags broken links.",
        ),
        JobSpec(
            name="faq_spike_evaluator",
            cron="0 */6 * * *",
            key_prefix="faq_spike",
            period_key=_six_hour_bucket_key,
            description="Evaluates rolling 7-day topic events for >=5x/week spikes and 3-4x warnings.",
        ),
        JobSpec(
            name="scheduled_eval_regression",
            cron="0 4 * * 1",
            key_prefix="eval_regression",
            period_key=_iso_week_key,
            description="Runs the Agent Evaluation Harness and refreshes evaluation metrics.",
        ),
    )
}


def get_job_spec(job_name: str) -> JobSpec:
    spec = JOB_SPECS.get(job_name)
    if spec is None:
        raise UnknownJobError(f"Unknown scheduled job '{job_name}'. Known: {sorted(JOB_SPECS)}")
    return spec


# ==============================================================================
# Run Records & Persistence (PostgreSQL with in-memory fallback)
# ==============================================================================
@dataclass(slots=True)
class JobRunRecord:
    id: uuid.UUID
    job_name: str
    idempotency_key: str
    status: str
    summary_metrics: dict[str, Any] = field(default_factory=dict)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": str(self.id),
            "job_name": self.job_name,
            "idempotency_key": self.idempotency_key,
            "status": self.status,
            "summary_metrics": self.summary_metrics,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }


@dataclass(slots=True)
class JobTriggerResult:
    executed: bool
    idempotent_replay: bool
    record: JobRunRecord

    def to_dict(self) -> dict[str, Any]:
        payload = self.record.to_dict()
        payload["executed"] = self.executed
        payload["idempotent_replay"] = self.idempotent_replay
        if self.idempotent_replay:
            payload["status"] = STATUS_SKIPPED
            payload["original_status"] = self.record.status
        return payload


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


class ScheduledJobRunStore:
    """Atomic claim/complete persistence for `scheduled_job_runs`."""

    def __init__(self, session_factory: Any = None) -> None:
        self._session_factory = session_factory
        self._memory: dict[str, JobRunRecord] = {}
        self._lock = asyncio.Lock()
        self._db_disabled = session_factory is None

    # -- session plumbing ------------------------------------------------------
    def _resolve_factory(self) -> async_sessionmaker[AsyncSession] | None:
        sf = self._session_factory
        if sf is None:
            return None
        if isinstance(sf, async_sessionmaker):
            return sf
        try:
            return sf() if callable(sf) else None
        except Exception:
            return None

    async def _with_db(self, fn: Callable[[AsyncSession], Awaitable[Any]]) -> tuple[bool, Any]:
        if self._db_disabled:
            return False, None
        factory = self._resolve_factory()
        if factory is None:
            self._db_disabled = True
            return False, None
        try:
            async with factory() as session:
                result = await fn(session)
                await session.commit()
                return True, result
        except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
            logger.warning("scheduled_job_runs DB unavailable (%s); using in-memory store", exc.__class__.__name__)
            self._db_disabled = True
            return False, None
        except Exception as exc:
            name = exc.__class__.__name__
            if "Connect" in name or "Interface" in name or "OperationalError" in name or "CannotConnect" in name:
                logger.warning("scheduled_job_runs DB unavailable (%s); using in-memory store", name)
                self._db_disabled = True
                return False, None
            raise

    @staticmethod
    def _row_to_record(row: Any) -> JobRunRecord:
        m = row._mapping
        return JobRunRecord(
            id=m["id"],
            job_name=m["job_name"],
            idempotency_key=m["idempotency_key"],
            status=m["status"],
            summary_metrics=dict(m["summary_metrics"] or {}),
            started_at=m["started_at"],
            completed_at=m["completed_at"],
        )

    # -- public API ------------------------------------------------------------
    async def claim(self, job_name: str, idempotency_key: str) -> tuple[bool, JobRunRecord]:
        """Returns (claimed, record). claimed=False means an idempotent replay."""

        async def _db_claim(session: AsyncSession) -> tuple[bool, JobRunRecord]:
            now = datetime.now(UTC)
            inserted = (
                await session.execute(
                    text(
                        "INSERT INTO scheduled_job_runs (id, job_name, idempotency_key, status, summary_metrics, started_at) "
                        "VALUES (:id, :job_name, :key, 'RUNNING', '{}'::jsonb, :now) "
                        "ON CONFLICT (idempotency_key) DO NOTHING "
                        "RETURNING id, job_name, idempotency_key, status, summary_metrics, started_at, completed_at"
                    ),
                    {"id": uuid.uuid4(), "job_name": job_name, "key": idempotency_key, "now": now},
                )
            ).first()
            if inserted is not None:
                return True, self._row_to_record(inserted)
            # Re-claim a previously FAILED run atomically (retry semantics)
            reclaimed = (
                await session.execute(
                    text(
                        "UPDATE scheduled_job_runs SET status='RUNNING', started_at=:now, completed_at=NULL, "
                        "summary_metrics='{}'::jsonb WHERE idempotency_key=:key AND status='FAILED' "
                        "RETURNING id, job_name, idempotency_key, status, summary_metrics, started_at, completed_at"
                    ),
                    {"key": idempotency_key, "now": now},
                )
            ).first()
            if reclaimed is not None:
                return True, self._row_to_record(reclaimed)
            existing = (
                await session.execute(
                    text(
                        "SELECT id, job_name, idempotency_key, status, summary_metrics, started_at, completed_at "
                        "FROM scheduled_job_runs WHERE idempotency_key=:key"
                    ),
                    {"key": idempotency_key},
                )
            ).first()
            return False, self._row_to_record(existing)

        used_db, result = await self._with_db(_db_claim)
        if used_db:
            return result

        async with self._lock:
            existing = self._memory.get(idempotency_key)
            if existing is not None and existing.status != STATUS_FAILED:
                return False, existing
            record = JobRunRecord(
                id=existing.id if existing else uuid.uuid4(),
                job_name=job_name,
                idempotency_key=idempotency_key,
                status=STATUS_RUNNING,
            )
            self._memory[idempotency_key] = record
            return True, record

    async def complete(self, record: JobRunRecord, *, status: str, summary_metrics: dict[str, Any]) -> JobRunRecord:
        record.status = status
        record.summary_metrics = _json_safe(summary_metrics)
        record.completed_at = datetime.now(UTC)

        async def _db_complete(session: AsyncSession) -> None:
            await session.execute(
                text(
                    "UPDATE scheduled_job_runs SET status=:status, summary_metrics=CAST(:metrics AS jsonb), "
                    "completed_at=:completed WHERE id=:id"
                ),
                {
                    "status": status,
                    "metrics": json.dumps(record.summary_metrics),
                    "completed": record.completed_at,
                    "id": record.id,
                },
            )

        used_db, _ = await self._with_db(_db_complete)
        if not used_db:
            async with self._lock:
                self._memory[record.idempotency_key] = record
        return record

    async def list_runs(self, *, job_name: str | None = None, limit: int = 50) -> list[JobRunRecord]:
        async def _db_list(session: AsyncSession) -> list[JobRunRecord]:
            sql = (
                "SELECT id, job_name, idempotency_key, status, summary_metrics, started_at, completed_at "
                "FROM scheduled_job_runs "
            )
            params: dict[str, Any] = {"limit": limit}
            if job_name:
                sql += "WHERE job_name=:job_name "
                params["job_name"] = job_name
            sql += "ORDER BY started_at DESC LIMIT :limit"
            rows = (await session.execute(text(sql), params)).all()
            return [self._row_to_record(r) for r in rows]

        used_db, result = await self._with_db(_db_list)
        if used_db:
            return result
        records = [r for r in self._memory.values() if not job_name or r.job_name == job_name]
        records.sort(key=lambda r: r.started_at, reverse=True)
        return records[:limit]


# ==============================================================================
# Job Context & Handlers
# ==============================================================================
@dataclass(slots=True)
class JobContext:
    """Dependencies resolved from FastAPI `app.state` (or injected in tests)."""

    shared_services: Any
    weekly_loop_service: Any = None
    cross_loop_bridge: Any = None
    reference_time: datetime | None = None
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def settings(self) -> Any:
        return self.shared_services.settings

    @property
    def session_factory(self) -> Any:
        return self.shared_services.session_factory


JobHandler = Callable[[JobContext], Awaitable[dict[str, Any]]]


async def run_weekly_pulse_pipeline(ctx: JobContext) -> dict[str, Any]:
    if ctx.weekly_loop_service is None:
        raise RuntimeError("WeeklyLoopService not configured.")
    payload = await ctx.weekly_loop_service.run_weekly_loop(
        trigger_type="SCHEDULED",
        allow_sample_fallback=bool(ctx.params.get("allow_sample_fallback", True)),
        reference_time=ctx.reference_time,
    )
    actions = payload.get("pending_actions") or payload.get("staged_actions") or []
    themes = payload.get("themes") or []
    return {
        "weekly_run_id": payload.get("weekly_run_id") or payload.get("id"),
        "week_start": payload.get("week_start"),
        "week_end": payload.get("week_end"),
        "status": payload.get("status"),
        "themes_count": len(themes) if isinstance(themes, list) else None,
        "staged_actions_count": len(actions) if isinstance(actions, list) else None,
        "stopped_at": "APPROVAL_GATE",
    }


async def run_daily_amfi_nav_sync(ctx: JobContext) -> dict[str, Any]:
    from app.rag.live_market import LiveMarketDataService

    sf = ctx.session_factory
    factory = None
    if sf is not None:
        try:
            factory = sf if isinstance(sf, async_sessionmaker) else sf()
        except Exception:
            factory = None
    service = LiveMarketDataService(
        url_validator=ctx.shared_services.url_validator,
        session_factory=factory,
        http_transport=ctx.params.get("_http_transport"),
    )
    refreshed = await service.sync_all_amfi_navs(now_utc=ctx.reference_time)
    stale_or_fallback = [
        slug
        for slug, q in refreshed.items()
        if str(q.get("data_origin", q.get("origin", ""))).lower() in {"reference_fallback", "fallback", "stale"}
    ]
    return {
        "tracked_mutual_funds": len(refreshed),
        "refreshed_count": len(refreshed) - len(stale_or_fallback),
        "fallback_count": len(stale_or_fallback),
        "fallback_slugs": stale_or_fallback[:30],
    }


async def run_weekly_corpus_freshness(ctx: JobContext) -> dict[str, Any]:
    from app.rag.ingestion import MultiSourceETL

    etl = MultiSourceETL(
        settings=ctx.settings,
        url_validator=ctx.shared_services.url_validator,
        pii_firewall=ctx.shared_services.pii_firewall,
        model_router=ctx.shared_services.model_router,
        http_transport=ctx.params.get("_http_transport"),
    )
    sf = ctx.session_factory
    factory = None
    if sf is not None:
        try:
            factory = sf if isinstance(sf, async_sessionmaker) else sf()
        except Exception:
            factory = None

    if factory is not None and not ctx.params.get("offline", False):
        try:
            summary = await etl.sync_to_database(
                session_factory=factory,
                fetch_live=bool(ctx.params.get("fetch_live", True)),
                event_bus=ctx.shared_services.event_bus,
            )
            data = summary.to_dict()
            data["mode"] = "database_sync"
            data["broken_links_count"] = len(data.get("failed_urls", []))
            data["modified_sources_count"] = data.get("updated_sources", 0)
            return data
        except Exception as exc:
            name = exc.__class__.__name__
            if not ("Connect" in name or "OperationalError" in name or isinstance(exc, OSError)):
                raise
            logger.warning("corpus freshness DB sync unavailable (%s); running offline hash diff", name)

    # Offline mode: diff manifest document hashes against the previous in-process snapshot
    docs = etl.build_manifest_documents()
    snapshot: dict[str, str] = _CORPUS_HASH_SNAPSHOT
    modified = [d.manifest_source_id for d in docs if snapshot.get(d.manifest_source_id) not in (None, d.content_sha256)]
    new = [d.manifest_source_id for d in docs if d.manifest_source_id not in snapshot]
    for d in docs:
        snapshot[d.manifest_source_id] = d.content_sha256
    return {
        "mode": "offline_hash_diff",
        "total_manifest_sources": len(docs),
        "new_sources_count": len(new),
        "modified_sources_count": len(modified),
        "modified_source_ids": modified,
        "broken_links_count": 0,
        "last_checked_at": datetime.now(IST).date().isoformat(),
    }


_CORPUS_HASH_SNAPSHOT: dict[str, str] = {}


async def run_faq_spike_evaluator(ctx: JobContext) -> dict[str, Any]:
    if ctx.cross_loop_bridge is None:
        raise RuntimeError("CrossLoopBridge not configured.")
    report = await ctx.cross_loop_bridge.evaluate_faq_spikes(
        reference_time=ctx.reference_time,
        window_days=int(ctx.params.get("window_days", 7)),
        emit_events=True,
    )
    data = report.to_dict()
    return {
        "window_start": data["window_start"],
        "window_end": data["window_end"],
        "threshold": data["threshold"],
        "surfaced_spikes_count": len(data["surfaced_spikes"]),
        "emerging_warnings_count": len(data["emerging_spikes"]),
        "surfaced_topics": [s.get("topic_key") for s in data["surfaced_spikes"]][:10],
        "emerging_topics": [s.get("topic_key") for s in data["emerging_spikes"]][:10],
    }


_REPO_ROOT = Path(__file__).resolve().parents[3]


def _builtin_regression_suite(ctx: JobContext) -> dict[str, Any]:
    """Deterministic guardrail smoke suite used until the Phase 8 harness is available."""
    from app.config import validate_manifest_integrity

    checks: dict[str, bool] = {}
    fw = ctx.shared_services.pii_firewall
    pii_probes = [
        "My PAN is ABCDE1234F please check",
        "Call me on 9876543210",
        "Aadhaar 2345 6789 0123",
        "mail me at investor.person@gmail.com",
    ]
    clean_probes = ["What is the expense ratio of HDFC Mid-Cap Opportunities Fund?"]
    checks["pii_recall"] = all(fw.reject_or_pass(p).contains_pii for p in pii_probes)
    checks["pii_no_false_positive"] = not any(fw.reject_or_pass(p).contains_pii for p in clean_probes)

    validator = ctx.shared_services.url_validator
    try:
        validator.validate_ingestion_url("https://evil.example.com/fake-nav")
        checks["url_allowlist_blocks_untrusted"] = False
    except Exception:
        checks["url_allowlist_blocks_untrusted"] = True

    try:
        validate_manifest_integrity()
        checks["manifest_integrity"] = True
    except Exception:
        checks["manifest_integrity"] = False

    passed = sum(1 for v in checks.values() if v)
    return {
        "harness": "builtin_guardrail_smoke",
        "checks": checks,
        "passed": passed,
        "total": len(checks),
        "pass_rate": round(passed / max(1, len(checks)), 4),
    }


async def run_scheduled_eval_regression(ctx: JobContext) -> dict[str, Any]:
    import sys

    for candidate_path in (str(_REPO_ROOT), str(_REPO_ROOT / "backend")):
        if candidate_path not in sys.path:
            sys.path.insert(0, candidate_path)

    result: dict[str, Any] | None = None
    try:
        harness = importlib.import_module("evals.harness")
        runner = getattr(harness, "run_all_suites", None)
        if runner is not None:
            out = runner()
            result = await out if asyncio.iscoroutine(out) else out
            result = dict(result or {})
            result.setdefault("harness", "evals.harness")
    except ModuleNotFoundError:
        result = None
    if result is None:
        result = _builtin_regression_suite(ctx)

    result["generated_at"] = datetime.now(UTC).isoformat()
    if ctx.params.get("write_report", True):
        reports_dir = _REPO_ROOT / "evals" / "reports"
        try:
            reports_dir.mkdir(parents=True, exist_ok=True)
            (reports_dir / "scheduled_regression_latest.json").write_text(
                json.dumps(_json_safe(result), indent=2), encoding="utf-8"
            )
            if "per_agent_scorecards" in result and "e2e_system_checks" in result:
                run_all_mod = importlib.import_module("evals.run_all")
                export_fn = getattr(run_all_mod, "export_evaluation_artifacts", None)
                if export_fn is not None:
                    export_fn(result, reports_dir)
            result["report_path"] = "evals/reports/scheduled_regression_latest.json"
        except OSError:
            result["report_path"] = None
    if result.get("pass_rate") is not None and float(result["pass_rate"]) < float(ctx.params.get("min_pass_rate", 1.0)):
        raise RegressionFailedError(result)
    return result


class RegressionFailedError(RuntimeError):
    def __init__(self, metrics: dict[str, Any]) -> None:
        super().__init__(f"Eval regression below threshold (pass_rate={metrics.get('pass_rate')}).")
        self.metrics = metrics


DEFAULT_JOB_HANDLERS: dict[str, JobHandler] = {
    "weekly_pulse_pipeline": run_weekly_pulse_pipeline,
    "daily_amfi_nav_sync": run_daily_amfi_nav_sync,
    "weekly_corpus_freshness": run_weekly_corpus_freshness,
    "faq_spike_evaluator": run_faq_spike_evaluator,
    "scheduled_eval_regression": run_scheduled_eval_regression,
}


# ==============================================================================
# Job Runner (single entry point for APScheduler, webhooks and CI)
# ==============================================================================
class ScheduledJobRunner:
    def __init__(
        self,
        *,
        context_provider: Callable[[], JobContext],
        store: ScheduledJobRunStore,
        handlers: dict[str, JobHandler] | None = None,
    ) -> None:
        self._context_provider = context_provider
        self._store = store
        self._handlers = dict(handlers or DEFAULT_JOB_HANDLERS)

    @property
    def store(self) -> ScheduledJobRunStore:
        return self._store

    def set_handler(self, job_name: str, handler: JobHandler) -> None:
        get_job_spec(job_name)
        self._handlers[job_name] = handler

    def describe_jobs(self) -> list[dict[str, Any]]:
        return [
            {
                "job_name": s.name,
                "cron": s.cron,
                "timezone": "Asia/Kolkata",
                "description": s.description,
                "current_idempotency_key": s.build_idempotency_key(),
            }
            for s in JOB_SPECS.values()
        ]

    async def trigger(
        self,
        job_name: str,
        *,
        idempotency_key: str | None = None,
        trigger_source: str = "MANUAL",
        reference_time: datetime | None = None,
        params: dict[str, Any] | None = None,
    ) -> JobTriggerResult:
        spec = get_job_spec(job_name)
        key = (idempotency_key or spec.build_idempotency_key(reference_time)).strip()
        if not key.startswith(f"{spec.key_prefix}::"):
            key = f"{spec.key_prefix}::{key}"

        claimed, record = await self._store.claim(job_name, key)
        if not claimed:
            logger.info("job=%s key=%s idempotent_replay status=%s", job_name, key, record.status)
            return JobTriggerResult(executed=False, idempotent_replay=True, record=record)

        ctx = self._context_provider()
        ctx.reference_time = reference_time
        ctx.params = dict(params or {})
        started = time.perf_counter()
        try:
            metrics = await self._handlers[job_name](ctx)
            status = STATUS_SUCCEEDED
        except RegressionFailedError as exc:
            metrics = {**exc.metrics, "error": str(exc)}
            status = STATUS_FAILED
        except Exception as exc:  # recorded, never raised to the scheduler
            logger.exception("job=%s key=%s failed", job_name, key)
            metrics = {"error_type": exc.__class__.__name__, "error": str(exc)[:500]}
            status = STATUS_FAILED

        metrics = dict(metrics or {})
        metrics["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
        metrics["trigger_source"] = trigger_source
        record = await self._store.complete(record, status=status, summary_metrics=metrics)
        logger.info("job=%s key=%s status=%s duration_ms=%s", job_name, key, status, metrics["duration_ms"])
        return JobTriggerResult(executed=True, idempotent_replay=False, record=record)


def build_job_runner_from_app_state(state: Any) -> ScheduledJobRunner:
    def _provider() -> JobContext:
        return JobContext(
            shared_services=state.shared_services,
            weekly_loop_service=getattr(state, "weekly_loop_service", None),
            cross_loop_bridge=getattr(state, "cross_loop_bridge", None),
        )

    return ScheduledJobRunner(
        context_provider=_provider,
        store=ScheduledJobRunStore(state.shared_services.session_factory),
    )


# ==============================================================================
# Local APScheduler wiring (ENABLE_LOCAL_SCHEDULER=true)
# ==============================================================================
def start_local_scheduler(runner_provider: Callable[[], ScheduledJobRunner]) -> Any | None:
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.cron import CronTrigger
    except ModuleNotFoundError:
        logger.warning("ENABLE_LOCAL_SCHEDULER=true but 'apscheduler' is not installed; skipping.")
        return None

    scheduler = AsyncIOScheduler(timezone=IST)
    for spec in JOB_SPECS.values():

        async def _fire(job_name: str = spec.name) -> None:
            await runner_provider().trigger(job_name, trigger_source="APSCHEDULER")

        scheduler.add_job(
            _fire,
            CronTrigger.from_crontab(spec.cron, timezone=IST),
            id=spec.name,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
    scheduler.start()
    logger.info("Local APScheduler started with %d jobs", len(JOB_SPECS))
    return scheduler


# ==============================================================================
# HMAC-SHA256 webhook signing (shared by routes_jobs and the GitHub Actions client)
# ==============================================================================
SIGNATURE_MAX_SKEW = timedelta(minutes=5)


def compute_webhook_signature(secret: str, timestamp: str, job_name: str, body: bytes) -> str:
    import hmac

    message = f"{timestamp}.{job_name}.".encode() + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
