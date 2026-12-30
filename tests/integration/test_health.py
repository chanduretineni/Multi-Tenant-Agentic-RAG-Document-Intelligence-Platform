from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.main import create_app

pytestmark = pytest.mark.integration


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        yield client


@pytest.mark.asyncio
async def test_healthz_is_public_and_always_ok(async_engine: AsyncEngine) -> None:
    app = create_app(session_factory=lambda: async_sessionmaker(async_engine))
    async with _client(app) as client:
        res = await client.get("/healthz")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_readyz_ok_after_startup_checks(async_engine: AsyncEngine) -> None:
    app = create_app(session_factory=lambda: async_sessionmaker(async_engine))
    async with app.router.lifespan_context(app), _client(app) as client:
        res = await client.get("/readyz")
    assert res.status_code == 200
    assert res.json() == {"status": "ready"}


@pytest.mark.asyncio
async def test_readyz_503_until_startup_checks_have_passed(async_engine: AsyncEngine) -> None:
    app = create_app(session_factory=lambda: async_sessionmaker(async_engine))
    async with _client(app) as client:  # lifespan not run, so the flag is unset
        res = await client.get("/readyz")
    assert res.status_code == 503
    assert res.json()["failing"] == ["startup_checks"]
    assert res.json()["error"]["code"] == "upstream_unavailable"


@pytest.mark.asyncio
async def test_readyz_lists_every_failing_component(async_engine: AsyncEngine) -> None:
    dead_db = create_async_engine("postgresql+asyncpg://rag:rag@127.0.0.1:1/rag")
    app = create_app(session_factory=lambda: async_sessionmaker(dead_db))
    app.state.startup_checks_ok = True
    try:
        with (
            patch(
                "app.api.routers.health.aioredis.Redis.from_url", side_effect=OSError("redis down")
            ),
            patch("app.storage.s3.S3Storage.head_bucket", side_effect=OSError("s3 down")),
        ):
            async with _client(app) as client:
                res = await client.get("/readyz")
    finally:
        await dead_db.dispose()
    assert res.status_code == 503
    assert res.json()["failing"] == ["postgres", "redis", "s3"]
