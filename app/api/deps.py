from __future__ import annotations

import math
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.context import get_auth_context
from app.core.errors import RateLimited
from app.db.session_async import get_session
from app.storage.s3 import S3Storage, get_s3_storage


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """Dependency for acquiring an AsyncSession."""
    async for session in get_session():
        yield session


def get_storage() -> S3Storage:
    """Dependency for S3Storage client."""
    return get_s3_storage()


def rate_limit(cost_setting_name: str) -> Callable[[Request, Response], Awaitable[None]]:
    """Dependency factory: charge `settings.<cost_setting_name>` tokens to the caller's tenant."""

    async def dependency(request: Request, response: Response) -> None:
        limiter = getattr(request.app.state, "rate_limiter", None)
        if limiter is None:  # lifespan not run (e.g. bare ASGI test clients)
            return
        cost = int(getattr(get_settings(), cost_setting_name))
        result = await limiter.acquire(get_auth_context().tenant_id, cost)
        if not result.allowed:
            exc = RateLimited(retry_after_s=max(1, math.ceil(result.retry_after_ms / 1000)))
            exc.headers["X-RateLimit-Remaining"] = str(result.remaining)
            raise exc
        response.headers["X-RateLimit-Remaining"] = str(result.remaining)

    return dependency
