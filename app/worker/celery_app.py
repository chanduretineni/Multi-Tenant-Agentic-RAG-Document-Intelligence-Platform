from __future__ import annotations

import sys
from typing import Any

import structlog
from celery import Celery  # type: ignore[import-untyped]
from celery.signals import worker_process_init, worker_ready  # type: ignore[import-untyped]

from app.config import get_settings
from app.providers.startup_checks import run_startup_checks_sync

logger = structlog.get_logger(__name__)

settings = get_settings()
celery_app = Celery("rag", broker=settings.REDIS_BROKER_URL)
celery_app.conf.update(
    task_default_queue="ingestion",
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
)


@worker_process_init.connect  # type: ignore[untyped-decorator]
def on_worker_process_init(**kwargs: Any) -> None:
    try:
        run_startup_checks_sync()
    except Exception as exc:
        logger.error("celery_worker_startup_check_failed", error=str(exc))
        sys.exit(1)


@worker_ready.connect  # type: ignore[untyped-decorator]
def on_worker_ready(**kwargs: Any) -> None:
    try:
        run_startup_checks_sync()
    except Exception as exc:
        logger.error("celery_worker_startup_check_failed", error=str(exc))
        sys.exit(1)
