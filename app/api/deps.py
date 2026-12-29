from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session_async import get_session
from app.storage.s3 import S3Storage, get_s3_storage


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """Dependency for acquiring an AsyncSession."""
    async for session in get_session():
        yield session


def get_storage() -> S3Storage:
    """Dependency for S3Storage client."""
    return get_s3_storage()
