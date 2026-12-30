"""Async (asyncpg) DB access. ONLY for app/api, app/agent, app/retrieval and app/auth."""

from __future__ import annotations

import functools
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings


def build_async_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_size=10, max_overflow=10, pool_pre_ping=True)


@functools.lru_cache(maxsize=1)
def get_async_engine() -> AsyncEngine:
    return build_async_engine(get_settings().DATABASE_URL_ASYNC)


@functools.lru_cache(maxsize=1)
def get_async_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_async_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding one AsyncSession per request."""
    async with get_async_sessionmaker()() as session:
        yield session
