from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

from fastapi import APIRouter, Query

router = APIRouter(prefix="/api/evals", tags=["AI Evaluations"])

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REPORTS_DIR = _REPO_ROOT / "evals" / "reports"


def _ensure_repo_root_on_path() -> None:
    for p in (str(_REPO_ROOT), str(_REPO_ROOT / "backend")):
        if p not in sys.path:
            sys.path.insert(0, p)


@router.get("/latest")
async def get_latest_evaluation_report(
    refresh: bool = Query(
        default=False,
        description="When True, re-runs the full Agent Evaluation Harness and refreshes latest_results.json.",
    ),
) -> dict[str, Any]:
    """
    Returns the latest machine-readable Agent Evaluation Harness report (`evals/reports/latest_results.json`).
    If no persisted JSON report exists yet (or `refresh=true`), executes `evals.harness.run_all_suites()`
    and persists both `latest_results.json` and `evaluation_report.md`.
    """
    latest_json = _REPORTS_DIR / "latest_results.json"
    scheduled_json = _REPORTS_DIR / "scheduled_regression_latest.json"

    if not refresh:
        for candidate in (latest_json, scheduled_json):
            if candidate.is_file():
                try:
                    return json.loads(candidate.read_text(encoding="utf-8"))
                except Exception:
                    continue

    _ensure_repo_root_on_path()
    from evals.harness import run_all_suites
    from evals.run_all import export_evaluation_artifacts

    results = await run_all_suites()
    try:
        export_evaluation_artifacts(results, _REPORTS_DIR)
    except OSError:
        pass
    return results
