from __future__ import annotations

import traceback
import uuid
from typing import Literal

import structlog
from sqlalchemy import func, insert, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import DeadLetterJob, IngestionJob
from app.worker.job_state import transition

logger = structlog.get_logger(__name__)

RetryDecision = Literal["QUEUED", "DLQ", "skipped"]


def move_to_dlq(session: Session, job_id: uuid.UUID, exc: BaseException) -> bool:
    """One transaction: CAS `FAILED -> DLQ` and insert the persistent `dead_letter_jobs` row."""
    row = session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id, IngestionJob.status == "FAILED")
        .values(status="DLQ", updated_at=func.now())
        .returning(IngestionJob.tenant_id, IngestionJob.document_id, IngestionJob.attempts)
    ).one_or_none()
    if row is None:
        session.rollback()
        return False
    session.execute(
        insert(DeadLetterJob).values(
            job_id=job_id,
            tenant_id=row.tenant_id,
            document_id=row.document_id,
            error_class=type(exc).__name__,
            error_message=str(exc)[:4000],
            traceback="".join(traceback.format_exception(exc))[-20000:],
            attempts=row.attempts,
        )
    )
    session.commit()
    logger.error("job_moved_to_dlq", job_id=str(job_id), error_class=type(exc).__name__)
    return True


def decide_retry_or_dlq(
    session: Session,
    job_id: uuid.UUID,
    attempts: int,
    exc: BaseException,
    *,
    permanent: bool,
) -> RetryDecision:
    """Shared retry/DLQ decision for a job that is already `FAILED` (task and reconciler).

    `attempts` is the job's DB attempt counter (incremented at each claim), so the decision is
    identical whether the failure was seen by the task or by the reconciler. Permanent errors
    and exhausted retries (`attempts > INGEST_MAX_RETRIES`) go to the DLQ; otherwise the job is
    CAS'd `FAILED -> QUEUED`. The caller is responsible for the actual (re-)enqueue. Commits.
    """
    if permanent or attempts > get_settings().INGEST_MAX_RETRIES:
        return "DLQ" if move_to_dlq(session, job_id, exc) else "skipped"
    moved = transition(session, job_id, ["FAILED"], "QUEUED", queued_at=func.now())
    session.commit()
    return "QUEUED" if moved else "skipped"
