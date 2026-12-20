from __future__ import annotations

from collections.abc import AsyncGenerator
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import Engine, create_engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.security.log_sanitizer import register_sqlalchemy_pii_guard

_ACTIVE_DATABASE_URL_OVERRIDE: str | None = None


def set_active_database_url_override(raw_url: str | None) -> None:
    """Switch active runtime database URL (e.g. falling back to DATABASE_PUBLIC_URL) and reset pools."""
    global _ACTIVE_DATABASE_URL_OVERRIDE
    normalized_new = (raw_url or "").strip() or None
    if _ACTIVE_DATABASE_URL_OVERRIDE == normalized_new:
        return
    _ACTIVE_DATABASE_URL_OVERRIDE = normalized_new
    get_async_engine.cache_clear()
    get_async_session_factory.cache_clear()
    get_sync_engine.cache_clear()
    get_sync_session_factory.cache_clear()


def get_effective_database_url(settings: Settings | None = None) -> str:
    if _ACTIVE_DATABASE_URL_OVERRIDE:
        return _ACTIVE_DATABASE_URL_OVERRIDE
    cfg = settings or get_settings()
    return cfg.database_url


def get_effective_sync_database_url(settings: Settings | None = None) -> str:
    if _ACTIVE_DATABASE_URL_OVERRIDE:
        return normalize_sync_db_url(_ACTIVE_DATABASE_URL_OVERRIDE)
    cfg = settings or get_settings()
    return normalize_sync_db_url(cfg.database_sync_url or cfg.database_url)


def normalize_async_db_url(raw_url: str) -> str:
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql+asyncpg://", 1)
    if raw_url.startswith("postgresql://"):
        return raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if raw_url.startswith("postgresql+psycopg://"):
        return raw_url.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    return raw_url


def _strip_asyncpg_incompatible_query_params(async_url: str) -> tuple[str, dict[str, Any]]:
    """
    SQLAlchemy's asyncpg dialect forwards URL query params as kwargs to `asyncpg.connect()`,
    which does not accept `sslmode=...` as a keyword argument (expecting `ssl=...` instead).
    """
    parsed = urlparse(async_url)
    host = (parsed.hostname or "").lower()
    connect_args: dict[str, Any] = {}
    if "pooler.supabase.com" in host or "-pooler." in host or parsed.port == 6543:
        connect_args["statement_cache_size"] = 0

    if not parsed.query:
        return async_url, connect_args

    remaining_params: list[tuple[str, str]] = []
    for key, val in parse_qsl(parsed.query, keep_blank_values=True):
        if key.lower() == "sslmode":
            if val:
                connect_args["ssl"] = val
        else:
            remaining_params.append((key, val))

    cleaned_url = urlunparse(parsed._replace(query=urlencode(remaining_params)))
    return cleaned_url, connect_args


def normalize_sync_db_url(raw_url: str) -> str:
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql+psycopg://", 1)
    if raw_url.startswith("postgresql://"):
        return raw_url.replace("postgresql://", "postgresql+psycopg://", 1)
    if raw_url.startswith("postgresql+asyncpg://"):
        return raw_url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    return raw_url


def _asyncpg_connect_args(async_url: str) -> dict[str, Any]:
    _, connect_args = _strip_asyncpg_incompatible_query_params(async_url)
    return connect_args


@lru_cache(maxsize=1)
def get_async_engine() -> AsyncEngine:
    raw_async_url = normalize_async_db_url(get_effective_database_url())
    cleaned_url, connect_args = _strip_asyncpg_incompatible_query_params(raw_async_url)
    register_sqlalchemy_pii_guard(Session)
    return create_async_engine(
        cleaned_url,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


@lru_cache(maxsize=1)
def get_async_session_factory() -> async_sessionmaker[AsyncSession]:
    register_sqlalchemy_pii_guard(Session)
    return async_sessionmaker(
        bind=get_async_engine(),
        class_=AsyncSession,
        expire_on_commit=False,
    )


@lru_cache(maxsize=1)
def get_sync_engine() -> Engine:
    sync_url = get_effective_sync_database_url()
    register_sqlalchemy_pii_guard(Session)
    return create_engine(sync_url, pool_pre_ping=True)


@lru_cache(maxsize=1)
def get_sync_session_factory() -> sessionmaker[Session]:
    register_sqlalchemy_pii_guard(Session)
    return sessionmaker(bind=get_sync_engine(), expire_on_commit=False)


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async Zero-PII guarded database session."""
    factory = get_async_session_factory()
    async with factory() as session:
        yield session
