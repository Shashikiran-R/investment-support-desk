"""
HMAC-SHA256 signed scheduler webhook client (used by GitHub Actions cron and manual/CI runs).

Usage:
  SCHEDULER_BASE_URL=https://api.example.com SCHEDULER_WEBHOOK_HMAC_SECRET=... \
    python -m app.scheduler.trigger_client weekly_pulse_pipeline [--idempotency-key KEY]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import httpx

from app.scheduler.jobs import JOB_SPECS, compute_webhook_signature


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("job_name", choices=sorted(JOB_SPECS))
    parser.add_argument("--idempotency-key", default=None)
    parser.add_argument("--trigger-source", default="GITHUB_ACTIONS")
    parser.add_argument("--timeout", type=float, default=600.0)
    args = parser.parse_args()

    base_url = os.environ["SCHEDULER_BASE_URL"].rstrip("/")
    secret = os.environ["SCHEDULER_WEBHOOK_HMAC_SECRET"]
    payload: dict[str, object] = {"trigger_source": args.trigger_source}
    if args.idempotency_key:
        payload["idempotency_key"] = args.idempotency_key
    body = json.dumps(payload, separators=(",", ":")).encode()
    ts = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-ISD-Timestamp": ts,
        "X-ISD-Signature": compute_webhook_signature(secret, ts, args.job_name, body),
    }
    resp = httpx.post(f"{base_url}/api/internal/jobs/{args.job_name}", content=body, headers=headers, timeout=args.timeout)
    print(json.dumps({"http_status": resp.status_code, "response": _safe_json(resp)}, indent=2))
    if resp.status_code != 200:
        return 1
    data = resp.json()
    return 0 if data.get("status") in ("SUCCEEDED", "SKIPPED_IDEMPOTENT") else 2


def _safe_json(resp: httpx.Response) -> object:
    try:
        return resp.json()
    except ValueError:
        return resp.text[:500]


if __name__ == "__main__":
    sys.exit(main())
