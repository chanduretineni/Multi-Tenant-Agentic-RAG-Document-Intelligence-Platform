from __future__ import annotations

import asyncio
import sys
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Mapping

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db.session_sync import build_sync_engine
from app.providers.embeddings.mock import MockEmbedder
from app.storage.s3 import get_s3_storage
from app.worker.resources import WorkerResources, set_worker_resources


def pytest_asyncio_loop_factories(
    config: pytest.Config, item: pytest.Item
) -> Mapping[str, Callable[[], asyncio.AbstractEventLoop]]:
    """psycopg async (LangGraph checkpointer) cannot run on Windows' ProactorEventLoop."""
    if sys.platform == "win32" and item.path.name in (
        "test_agent_graph.py",
        "test_sse_stream.py",
        "test_approve_flow.py",
        "test_seed_demo.py",
        "test_e2e_api.py",
        "test_tracing_failure_isolated.py",
        "test_tier2_smoke.py",
    ):
        return {"selector": asyncio.SelectorEventLoop}
    return {"default": asyncio.new_event_loop}


def _alembic_config(url: str) -> Config:
    cfg = Config("alembic.ini")
    cfg.attributes["sqlalchemy_url"] = url
    return cfg


@pytest.fixture(scope="session")
def test_db_urls() -> Iterator[tuple[str, str]]:
    """Create a throwaway database, migrate it to head, yield (sync_url, async_url)."""
    settings = get_settings()
    sync_url = make_url(settings.DATABASE_URL_SYNC)
    async_url = make_url(settings.DATABASE_URL_ASYNC)
    db_name = f"rag_test_{uuid.uuid4().hex[:12]}"

    admin = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))

    test_sync = sync_url.set(database=db_name).render_as_string(hide_password=False)
    test_async = async_url.set(database=db_name).render_as_string(hide_password=False)
    try:
        command.upgrade(_alembic_config(test_sync), "head")
        yield test_sync, test_async
    finally:
        with admin.connect() as conn:
            conn.execute(
                text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :d"),
                {"d": db_name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        admin.dispose()


@pytest.fixture(scope="session")
def sync_engine(test_db_urls: tuple[str, str]) -> Iterator[Engine]:
    engine = build_sync_engine(test_db_urls[0])
    yield engine
    engine.dispose()


@pytest.fixture
async def async_engine(test_db_urls: tuple[str, str]) -> AsyncIterator[AsyncEngine]:
    # Function-scoped: asyncpg connections are bound to the event loop that created them.
    engine = create_async_engine(test_db_urls[1], pool_pre_ping=True)
    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
def _truncate_tables(sync_engine: Engine) -> Iterator[None]:
    yield
    with sync_engine.begin() as conn:
        tables = conn.execute(
            text(
                "SELECT string_agg(quote_ident(tablename), ', ') FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            )
        ).scalar_one()
        if tables:
            conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
def worker_env(sync_engine: Engine) -> Iterator[WorkerResources]:
    """Point the Celery task/pipeline at the throwaway DB, real MinIO and a mock embedder."""
    resources = WorkerResources(
        session_factory=sessionmaker(sync_engine, expire_on_commit=False),
        storage=get_s3_storage(),
        embedder=MockEmbedder(dim=get_settings().EMBEDDING_DIM),
    )
    set_worker_resources(resources)
    yield resources
    set_worker_resources(None)
