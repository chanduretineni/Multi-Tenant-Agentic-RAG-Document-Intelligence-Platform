"""Sync (psycopg) DB access. ONLY for app/worker, app/ingestion and scripts/."""

from __future__ import annotations

import functools
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pgvector.psycopg import register_vector
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


def build_sync_engine(url: str) -> Engine:
    engine = create_engine(url, pool_pre_ping=True)

    @event.listens_for(engine, "connect")
    def _register_vector(dbapi_connection: Any, connection_record: Any) -> None:
        register_vector(dbapi_connection)

    return engine


@functools.lru_cache(maxsize=1)
def get_sync_engine() -> Engine:
    return build_sync_engine(get_settings().DATABASE_URL_SYNC)


@functools.lru_cache(maxsize=1)
def get_sync_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(get_sync_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Commit on success, roll back on any exception."""
    session = get_sync_sessionmaker()()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
