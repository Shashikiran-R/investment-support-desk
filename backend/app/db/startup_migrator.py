from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from app.config import Settings
from app.db.session import normalize_sync_db_url, set_active_database_url_override

logger = logging.getLogger("isd.db.migrator")

BACKEND_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = BACKEND_ROOT / "alembic.ini"
MIGRATIONS_DIR = BACKEND_ROOT / "app" / "db" / "migrations"


@dataclass
class MigrationRuntimeStatus:
    state: str = "not_started"  # not_started | running | retrying | succeeded
    attempts: int = 0
    active_endpoint: str = "none"  # none | primary | public_fallback
    active_host: str | None = None
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "state": self.state,
            "attempts": self.attempts,
            "active_endpoint": self.active_endpoint,
        }
        if self.active_host:
            payload["active_host"] = self.active_host
        if self.last_error:
            payload["last_error"] = self.last_error
        return payload


_MIGRATION_STATUS = MigrationRuntimeStatus()


def get_migration_status() -> dict[str, Any]:
    return _MIGRATION_STATUS.to_dict()


def _safe_host_label(raw_url: str) -> str:
    try:
        parsed = urlparse(raw_url)
        host = parsed.hostname or "unknown-host"
        port = parsed.port or 5432
        return f"{host}:{port}"
    except Exception:
        return "unknown-host"


def _candidate_database_urls(settings: Settings) -> list[tuple[str, str, str]]:
    """
    Returns ordered `(label, sync_probe_url, runtime_raw_url)` candidates.
    Tries primary `DATABASE_URL` (`*.railway.internal`) first, then falls back to
    `DATABASE_PUBLIC_URL` if configured and internal private routing refuses TCP connections.
    """
    candidates: list[tuple[str, str, str]] = []
    primary_raw = (settings.database_url or "").strip()
    primary_sync = (settings.database_sync_url or primary_raw).strip()
    if primary_sync:
        candidates.append(("primary", normalize_sync_db_url(primary_sync), primary_raw or primary_sync))

    public_raw = (settings.database_public_url or "").strip()
    if public_raw and public_raw not in {primary_raw, primary_sync}:
        candidates.append(("public_fallback", normalize_sync_db_url(public_raw), public_raw))

    return candidates


def _run_alembic_upgrade_head() -> None:
    alembic_cfg = Config(str(ALEMBIC_INI_PATH))
    alembic_cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    alembic_cfg.attributes["skip_logging_config"] = True
    command.upgrade(alembic_cfg, "head")


def try_connect_and_migrate_once(settings: Settings, connect_timeout_seconds: int = 4) -> bool:
    """
    Probes candidate PostgreSQL URLs and executes `alembic upgrade head` on the first
    reachable endpoint. Safe to call repeatedly from a background retry loop.
    """
    _MIGRATION_STATUS.attempts += 1
    _MIGRATION_STATUS.state = "running"

    errors: list[str] = []
    for label, sync_url, runtime_url in _candidate_database_urls(settings):
        host_label = _safe_host_label(sync_url)
        engine = create_engine(
            sync_url,
            pool_pre_ping=True,
            connect_args={"connect_timeout": connect_timeout_seconds},
        )
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            set_active_database_url_override(runtime_url)
            _run_alembic_upgrade_head()
            _MIGRATION_STATUS.state = "succeeded"
            _MIGRATION_STATUS.active_endpoint = label
            _MIGRATION_STATUS.active_host = host_label
            _MIGRATION_STATUS.last_error = None
            logger.info(
                "db_migration_succeeded attempt=%d endpoint=%s host=%s",
                _MIGRATION_STATUS.attempts,
                label,
                host_label,
            )
            return True
        except Exception as exc:
            err_summary = f"{label}({host_label}):{exc.__class__.__name__}"
            errors.append(err_summary)
        finally:
            engine.dispose()

    combined_error = "; ".join(errors) if errors else "NoDatabaseUrlConfigured"
    _MIGRATION_STATUS.state = "retrying"
    _MIGRATION_STATUS.active_endpoint = "none"
    _MIGRATION_STATUS.last_error = combined_error
    logger.warning(
        "db_migration_deferred attempt=%d status=retrying reason=%s",
        _MIGRATION_STATUS.attempts,
        combined_error,
    )
    return False


async def background_migration_retry_loop(
    settings: Settings,
    initial_delay_seconds: float = 5.0,
    max_delay_seconds: float = 15.0,
) -> None:
    """
    Keeps the FastAPI container healthy while retrying PostgreSQL connection and
    Alembic migrations in the background until the database container is ready.
    """
    delay = initial_delay_seconds
    while _MIGRATION_STATUS.state != "succeeded":
        await asyncio.sleep(delay)
        succeeded = await asyncio.to_thread(try_connect_and_migrate_once, settings, 4)
        if succeeded:
            return
        delay = min(max_delay_seconds, round(delay * 1.4, 1))
