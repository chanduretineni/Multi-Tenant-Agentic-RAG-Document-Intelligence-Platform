from __future__ import annotations

import random
import uuid
from typing import Any

import structlog
from sqlalchemy import func

from app.config import get_settings
from app.ingestion.errors import is_permanent
from app.ingestion.pipeline import process_job
from app.worker.celery_app import celery_app
from app.worker.dlq import move_to_dlq
from app.worker.job_state import ClaimedJob, claim_job, transition
from app.worker.resources import get_worker_resources

logger = structlog.get_logger(__name__)

_settings = get_settings()


def compute_countdown(retries: int) -> float:
    """Exponential backoff with +/-20% jitter: min(MAX, BASE * 2**retries) * U(0.8, 1.2)."""
    delay = min(_settings.INGEST_BACKOFF_MAX_S, _settings.INGEST_BACKOFF_BASE_S * (2.0**retries))
    return delay * random.uniform(0.8, 1.2)  # noqa: S311  # jitter, not security-sensitive


@celery_app.task(bind=True, name="ingest_document", max_retries=_settings.INGEST_MAX_RETRIES)  # type: ignore[untyped-decorator]
def ingest_document(self: Any, job_id: str) -> str:
    resources = get_worker_resources()
    session_factory = resources.session_factory
    job_uuid = uuid.UUID(job_id)

    with session_factory() as session:
        job = claim_job(session, job_uuid)
        session.commit()
    if job is None:
        logger.info("job_claim_lost", job_id=job_id)
        return "skipped"
    structlog.contextvars.bind_contextvars(tenant_id=job.tenant_id)

    try:
        completed = process_job(session_factory, resources.storage, resources.embedder, job_uuid)
    except Exception as exc:
        return _handle_failure(self, job, exc)
    return "COMPLETED" if completed else "skipped"


def _handle_failure(task: Any, job: ClaimedJob, exc: Exception) -> str:
    session_factory = get_worker_resources().session_factory
    permanent = is_permanent(exc)
    logger.warning(
        "job_attempt_failed",
        job_id=str(job.id),
        error_class=type(exc).__name__,
        error=str(exc),
        permanent=permanent,
        attempt=job.attempts,
    )
    with session_factory() as session:
        moved = transition(
            session,
            job.id,
            ["PROCESSING"],
            "FAILED",
            last_error=f"{type(exc).__name__}: {exc}"[:2000],
        )
        session.commit()
    if not moved:
        logger.warning("job_failure_cas_lost", job_id=str(job.id))
        return "skipped"

    if permanent or task.request.retries >= task.max_retries:
        with session_factory() as session:
            move_to_dlq(session, job.id, exc)
        return "DLQ"

    with session_factory() as session:
        transition(session, job.id, ["FAILED"], "QUEUED", queued_at=func.now())
        session.commit()
    countdown = compute_countdown(task.request.retries)
    logger.info("job_retry_scheduled", job_id=str(job.id), countdown=countdown)
    raise task.retry(exc=exc, countdown=countdown)
