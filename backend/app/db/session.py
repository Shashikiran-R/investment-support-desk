from __future__ import annotations

from collections.abc import AsyncGenerator
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import Engine, create_engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.security.log_sanitizer import register_sqlalchemy_pii_guard


def normalize_async_db_url(raw_url: str) -> str:
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql+asyncpg://", 1)
    if raw_url.startswith("postgresql://"):
        return raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if raw_url.startswith("postgresql+psycopg://"):
        return raw_url.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    return raw_url


def normalize_sync_db_url(raw_url: str) -> str:
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql+psycopg://", 1)
    if raw_url.startswith("postgresql://"):
        return raw_url.replace("postgresql://", "postgresql+psycopg://", 1)
    if raw_url.startswith("postgresql+asyncpg://"):
        return raw_url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    return raw_url


def _asyncpg_connect_args(async_url: str) -> dict[str, Any]:
    parsed = urlparse(async_url)
    host = (parsed.hostname or "").lower()
    connect_args: dict[str, Any] = {}
    # Disable asyncpg prepared statement caching when behind PgBouncer / Supabase pooler
    if "pooler.supabase.com" in host or "-pooler." in host or parsed.port == 6543:
        connect_args["statement_cache_size"] = 0
    return connect_args


@lru_cache(maxsize=1)
def get_async_engine() -> AsyncEngine:
    settings = get_settings()
    async_url = normalize_async_db_url(settings.database_url)
    register_sqlalchemy_pii_guard(Session)
    return create_async_engine(
        async_url,
        pool_pre_ping=True,
        connect_args=_asyncpg_connect_args(async_url),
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
    settings = get_settings()
    sync_url = normalize_sync_db_url(settings.database_sync_url or settings.database_url)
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
