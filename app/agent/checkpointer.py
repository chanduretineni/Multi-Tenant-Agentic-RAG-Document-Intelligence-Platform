"""LangGraph Postgres checkpointer. Import only after ``app.config`` (strict msgpack env)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import Settings


def create_checkpointer_pool(settings: Settings) -> AsyncConnectionPool:
    """Unopened pool; the saver requires ``autocommit`` and ``dict_row`` connections."""
    return AsyncConnectionPool(
        settings.LANGGRAPH_DATABASE_URL,
        max_size=10,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )


def create_checkpointer(pool: AsyncConnectionPool, settings: Settings) -> AsyncPostgresSaver:
    """``allowed_msgpack_modules=None`` is the strict built-in allowlist (no custom types)."""
    serde = JsonPlusSerializer(
        allowed_msgpack_modules=None if settings.LANGGRAPH_STRICT_MSGPACK else True
    )
    return AsyncPostgresSaver(pool, serde=serde)  # type: ignore[arg-type]


@asynccontextmanager
async def open_checkpointer(settings: Settings) -> AsyncIterator[AsyncPostgresSaver]:
    pool = create_checkpointer_pool(settings)
    await pool.open()
    try:
        yield create_checkpointer(pool, settings)
    finally:
        await pool.close()
