from __future__ import annotations

from collections.abc import Awaitable, Callable

import anyio
import redis.asyncio as aioredis
import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_storage
from app.config import get_settings
from app.db.session_async import get_session
from app.storage.s3 import S3Storage

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["health"])

CHECK_TIMEOUT_S = 3.0


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness: no dependencies."""
    return {"status": "ok"}


async def _run(name: str, check: Callable[[], Awaitable[object]], failing: list[str]) -> None:
    try:
        with anyio.fail_after(CHECK_TIMEOUT_S):
            await check()
    except Exception as exc:
        logger.warning("readiness_check_failed", component=name, error=str(exc))
        failing.append(name)


@router.get("/readyz")
async def readyz(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    storage: S3Storage = Depends(get_storage),  # noqa: B008
) -> JSONResponse:
    """Readiness: Postgres, Redis, the S3 bucket and the lifespan startup checks."""
    failing: list[str] = []

    async def postgres() -> None:
        await session.execute(text("SELECT 1"))

    async def redis() -> None:
        client = aioredis.Redis.from_url(get_settings().REDIS_CACHE_URL)
        try:
            await client.ping()
        finally:
            await client.aclose()

    async def s3() -> None:
        await anyio.to_thread.run_sync(storage.head_bucket)

    await _run("postgres", postgres, failing)
    await _run("redis", redis, failing)
    await _run("s3", s3, failing)
    if not getattr(request.app.state, "startup_checks_ok", False):
        failing.append("startup_checks")

    if failing:
        request_id = getattr(request.state, "request_id", None) or "unknown"
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "upstream_unavailable",
                    "message": f"not ready: {', '.join(failing)}",
                    "request_id": request_id,
                },
                "status": "unavailable",
                "failing": failing,
            },
        )
    return JSONResponse(status_code=200, content={"status": "ready"})
