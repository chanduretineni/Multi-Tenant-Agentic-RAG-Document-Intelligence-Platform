"""Per-process worker resources, built post-fork in `worker_process_init`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.config import Settings, get_settings
from app.db.session_sync import get_sync_engine, get_sync_sessionmaker
from app.providers.factory import build_embedder
from app.providers.startup_checks import run_startup_checks_sync
from app.storage.s3 import build_s3_storage

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from app.providers.embeddings.base import Embedder
    from app.storage.s3 import S3Storage


@dataclass
class WorkerResources:
    session_factory: sessionmaker[Session]
    storage: S3Storage
    embedder: Embedder


_resources: WorkerResources | None = None


def init_worker_resources(settings: Settings | None = None) -> WorkerResources:
    """Build engine, S3 client and embedder, then run the sync startup checks."""
    global _resources
    cfg = settings or get_settings()
    embedder = build_embedder(cfg)
    run_startup_checks_sync(engine=get_sync_engine(), embedder=embedder, settings=cfg)
    _resources = WorkerResources(
        session_factory=get_sync_sessionmaker(),
        storage=build_s3_storage(cfg),
        embedder=embedder,
    )
    return _resources


def get_worker_resources() -> WorkerResources:
    return _resources if _resources is not None else init_worker_resources()


def set_worker_resources(resources: WorkerResources | None) -> None:
    """Override the process resources (tests)."""
    global _resources
    _resources = resources
