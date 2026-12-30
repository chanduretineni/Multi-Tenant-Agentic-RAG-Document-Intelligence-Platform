from __future__ import annotations

import sys
from typing import Any

import structlog
from celery import Celery  # type: ignore[import-untyped]
from celery.signals import (  # type: ignore[import-untyped]
    setup_logging,
    task_postrun,
    task_prerun,
    worker_process_init,
)
from sqlalchemy import text

from app.config import get_settings
from app.logging_config import configure_logging

logger = structlog.get_logger(__name__)

settings = get_settings()
celery_app = Celery(
    "rag",
    broker=settings.REDIS_BROKER_URL,
    include=["app.worker.tasks", "app.worker.reconciler"],
)
celery_app.conf.update(
    task_default_queue="ingestion",
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_transport_options={"visibility_timeout": 3600},
    broker_connection_retry_on_startup=True,
    task_time_limit=900,
    task_soft_time_limit=840,
    beat_schedule={
        "reconcile-stale-jobs": {
            "task": "reconcile_stale_jobs",
            "schedule": float(settings.RECONCILER_INTERVAL_S),
        }
    },
)


@setup_logging.connect  # type: ignore[untyped-decorator]
def on_setup_logging(**kwargs: Any) -> None:
    configure_logging(get_settings())


@worker_process_init.connect  # type: ignore[untyped-decorator]
def on_worker_process_init(**kwargs: Any) -> None:
    """Post-fork: build engine, S3 client and embedder, then run sync startup checks."""
    from app.worker.resources import init_worker_resources

    try:
        init_worker_resources()
    except Exception as exc:
        logger.error("celery_worker_startup_check_failed", error=str(exc))
        sys.exit(1)


@task_prerun.connect  # type: ignore[untyped-decorator]
def on_task_prerun(task: Any = None, args: Any = None, kwargs: Any = None, **extra: Any) -> None:
    job_id = args[0] if args else (kwargs or {}).get("job_id")
    context: dict[str, Any] = {}
    if job_id is not None:
        context["job_id"] = str(job_id)
    request_id = getattr(getattr(task, "request", None), "request_id", None)
    if request_id:
        context["request_id"] = str(request_id)
    if job_id is not None:
        try:
            from app.worker.resources import get_worker_resources

            with get_worker_resources().session_factory() as session:
                tenant_id = session.execute(
                    text("SELECT tenant_id FROM ingestion_jobs WHERE id = :id"), {"id": job_id}
                ).scalar()
            if tenant_id:
                context["tenant_id"] = str(tenant_id)
        except Exception:
            logger.warning("task_prerun_tenant_lookup_failed", job_id=str(job_id))
    structlog.contextvars.bind_contextvars(**context)


@task_postrun.connect  # type: ignore[untyped-decorator]
def on_task_postrun(**extra: Any) -> None:
    structlog.contextvars.unbind_contextvars("job_id", "tenant_id", "request_id")
