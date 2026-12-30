from __future__ import annotations

import random
import uuid
from typing import Any

import structlog
from celery.exceptions import Retry  # type: ignore[import-untyped]

from app.config import get_settings
from app.ingestion.errors import is_permanent
from app.ingestion.pipeline import process_job
from app.observability.timings import IngestionTimings
from app.worker.celery_app import celery_app
from app.worker.dlq import decide_retry_or_dlq
from app.worker.job_state import ClaimedJob, claim_job, transition
from app.worker.resources import get_worker_resources

logger = structlog.get_logger(__name__)

_settings = get_settings()


def compute_countdown(retries: int) -> float:
    """Exponential backoff with +/-20% jitter: min(MAX, BASE * 2**retries) * U(0.8, 1.2)."""
    delay = min(_settings.INGEST_BACKOFF_MAX_S, _settings.INGEST_BACKOFF_BASE_S * (2.0**retries))
    return delay * random.uniform(0.8, 1.2)  # noqa: S311  # jitter, not security-sensitive


def log_ingestion_job_summary(timings: IngestionTimings, job: ClaimedJob, status: str) -> None:
    logger.info(
        "ingestion_job_summary",
        **timings.to_log_dict(
            job_id=str(job.id), tenant_id=job.tenant_id, attempts=job.attempts, status=status
        ),
    )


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

    timings = IngestionTimings()
    try:
        completed = process_job(
            session_factory, resources.storage, resources.embedder, job_uuid, timings
        )
    except Exception as exc:
        status = "FAILED"
        try:
            status = _handle_failure(self, job, exc)
            return status
        except Retry:
            status = "RETRY"
            raise
        finally:
            log_ingestion_job_summary(timings, job, status)
    status = "COMPLETED" if completed else "skipped"
    log_ingestion_job_summary(timings, job, status)
    return status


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

    with session_factory() as session:
        decision = decide_retry_or_dlq(session, job.id, job.attempts, exc, permanent=permanent)
    if decision != "QUEUED":
        return decision
    countdown = compute_countdown(task.request.retries)
    logger.info("job_retry_scheduled", job_id=str(job.id), countdown=countdown)
    raise task.retry(exc=exc, countdown=countdown)
