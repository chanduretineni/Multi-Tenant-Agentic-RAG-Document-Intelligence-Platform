from __future__ import annotations

from celery import Celery  # type: ignore[import-untyped]

from app.config import get_settings

settings = get_settings()
celery_app = Celery("rag", broker=settings.REDIS_BROKER_URL)
celery_app.conf.update(
    task_default_queue="ingestion",
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
)
