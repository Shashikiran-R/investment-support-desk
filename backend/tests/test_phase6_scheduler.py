from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.scheduler.jobs import (
    JOB_SPECS,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SUCCEEDED,
    JobContext,
    ScheduledJobRunner,
    ScheduledJobRunStore,
    compute_webhook_signature,
)
from tests.test_phase5_mcp_and_approvals import _build_isolated_phase5_app

SECRET = "test-hmac-secret-0123456789abcdef"


def _build_app() -> tuple[Any, ScheduledJobRunner]:
    app, _resp, weekly, _guard, _disp, _bus = _build_isolated_phase5_app()
    object.__setattr__(app.state.shared_services.settings, "scheduler_webhook_hmac_secret", SECRET)

    def _provider() -> JobContext:
        return JobContext(
            shared_services=app.state.shared_services,
            weekly_loop_service=weekly,
            cross_loop_bridge=weekly.cross_loop_bridge,
        )

    runner = ScheduledJobRunner(context_provider=_provider, store=ScheduledJobRunStore(None))
    app.state.job_runner = runner
    return app, runner


def _signed_headers(job_name: str, body: bytes, *, secret: str = SECRET, ts: int | None = None) -> dict[str, str]:
    stamp = str(ts if ts is not None else int(time.time()))
    return {
        "Content-Type": "application/json",
        "X-ISD-Timestamp": stamp,
        "X-ISD-Signature": compute_webhook_signature(secret, stamp, job_name, body),
    }


def test_registry_has_five_jobs_with_expected_crons_and_keys() -> None:
    assert set(JOB_SPECS) == {
        "weekly_pulse_pipeline",
        "daily_amfi_nav_sync",
        "weekly_corpus_freshness",
        "faq_spike_evaluator",
        "scheduled_eval_regression",
    }
    assert JOB_SPECS["weekly_pulse_pipeline"].cron == "0 8 * * 1"
    moment = datetime(2026, 12, 10, 5, 0, tzinfo=UTC)  # 10:30 IST Thu, ISO W50
    assert JOB_SPECS["weekly_pulse_pipeline"].build_idempotency_key(moment) == "weekly_pulse::2026-W50"
    assert JOB_SPECS["faq_spike_evaluator"].build_idempotency_key(moment) == "faq_spike::2026-12-10T06"


@pytest.mark.parametrize("job_name", sorted(JOB_SPECS))
def test_each_job_runs_once_per_idempotency_key(job_name: str) -> None:
    """Exit criterion: triggering twice with the same key executes once."""
    _app, runner = _build_app()
    calls: list[str] = []

    async def _handler(ctx: JobContext) -> dict[str, Any]:
        calls.append(job_name)
        return {"ok": True}

    runner.set_handler(job_name, _handler)

    async def _run() -> None:
        first = await runner.trigger(job_name, idempotency_key="k1")
        second = await runner.trigger(job_name, idempotency_key="k1")
        assert first.executed and first.record.status == STATUS_SUCCEEDED
        assert not second.executed and second.idempotent_replay
        assert second.to_dict()["status"] == STATUS_SKIPPED
        rec = first.record
        assert rec.started_at and rec.completed_at and rec.summary_metrics["ok"] is True
        assert "duration_ms" in rec.summary_metrics

    asyncio.run(_run())
    assert calls == [job_name]


def test_concurrent_duplicate_triggers_execute_once() -> None:
    _app, runner = _build_app()
    calls = 0

    async def _handler(ctx: JobContext) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return {}

    runner.set_handler("faq_spike_evaluator", _handler)

    async def _run() -> list[Any]:
        return await asyncio.gather(*[runner.trigger("faq_spike_evaluator", idempotency_key="dup") for _ in range(5)])

    results = asyncio.run(_run())
    assert calls == 1
    assert sum(r.executed for r in results) == 1


def test_failed_run_is_recorded_and_retryable() -> None:
    _app, runner = _build_app()
    attempts = 0

    async def _flaky(ctx: JobContext) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient")
        return {"recovered": True}

    runner.set_handler("daily_amfi_nav_sync", _flaky)

    async def _run() -> None:
        first = await runner.trigger("daily_amfi_nav_sync", idempotency_key="d1")
        assert first.record.status == STATUS_FAILED
        assert first.record.summary_metrics["error_type"] == "RuntimeError"
        assert first.record.completed_at is not None
        second = await runner.trigger("daily_amfi_nav_sync", idempotency_key="d1")
        assert second.executed and second.record.status == STATUS_SUCCEEDED

    asyncio.run(_run())


def test_real_weekly_pulse_and_faq_spike_handlers_are_idempotent() -> None:
    app, runner = _build_app()

    async def _run() -> None:
        r1 = await runner.trigger("weekly_pulse_pipeline", idempotency_key="2026-W50")
        assert r1.record.status == STATUS_SUCCEEDED, r1.record.summary_metrics
        assert r1.record.idempotency_key == "weekly_pulse::2026-W50"
        r2 = await runner.trigger("weekly_pulse_pipeline", idempotency_key="weekly_pulse::2026-W50")
        assert r2.idempotent_replay
        s = await runner.trigger("faq_spike_evaluator")
        assert s.record.status == STATUS_SUCCEEDED, s.record.summary_metrics
        assert "surfaced_spikes_count" in s.record.summary_metrics

    asyncio.run(_run())
    with TestClient(app) as client:
        approvals = client.get("/api/approvals").json()["items"]
        weekly_ids = {a.get("weekly_run_id") for a in approvals if a.get("weekly_run_id")}
        assert len(weekly_ids) <= 1  # no duplicate pulse/actions from the replay


def test_eval_regression_and_offline_corpus_freshness() -> None:
    _app, runner = _build_app()

    async def _run() -> None:
        ev = await runner.trigger("scheduled_eval_regression", idempotency_key="t1", params={"write_report": False})
        assert ev.record.status == STATUS_SUCCEEDED, ev.record.summary_metrics
        assert ev.record.summary_metrics["pass_rate"] == 1.0
        cf = await runner.trigger("weekly_corpus_freshness", idempotency_key="t1", params={"offline": True})
        assert cf.record.status == STATUS_SUCCEEDED, cf.record.summary_metrics
        assert cf.record.summary_metrics["total_manifest_sources"] > 0

    asyncio.run(_run())


def test_webhook_hmac_auth_and_idempotency() -> None:
    app, runner = _build_app()
    calls = 0

    async def _handler(ctx: JobContext) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"n": calls}

    runner.set_handler("faq_spike_evaluator", _handler)
    path = "/api/internal/jobs/faq_spike_evaluator"
    body = json.dumps({"idempotency_key": "faq_spike::2026-12-17T18"}).encode()

    with TestClient(app) as client:
        assert client.post(path, content=body, headers={"Content-Type": "application/json"}).status_code == 401
        bad = _signed_headers("faq_spike_evaluator", body, secret="wrong")
        assert client.post(path, content=body, headers=bad).status_code == 401
        stale = _signed_headers("faq_spike_evaluator", body, ts=int(time.time()) - 3600)
        assert client.post(path, content=body, headers=stale).status_code == 401
        # Signature bound to job name: reuse on another job fails
        other = _signed_headers("faq_spike_evaluator", body)
        assert client.post("/api/internal/jobs/daily_amfi_nav_sync", content=body, headers=other).status_code == 401
        assert client.post("/api/internal/jobs/nope", content=body, headers=other).status_code == 404

        first = client.post(path, content=body, headers=_signed_headers("faq_spike_evaluator", body))
        second = client.post(path, content=body, headers=_signed_headers("faq_spike_evaluator", body))
        assert first.status_code == 200 and first.json()["status"] == STATUS_SUCCEEDED
        assert second.status_code == 200 and second.json()["status"] == STATUS_SKIPPED
        assert second.json()["run_id"] == first.json()["run_id"]
        assert calls == 1

        runs = client.get("/api/jobs/runs").json()["items"]
        assert len(runs) == 1 and runs[0]["completed_at"]
        assert len(client.get("/api/jobs").json()["jobs"]) == 5
