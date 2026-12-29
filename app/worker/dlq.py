from __future__ import annotations

import traceback
import uuid

import structlog
from sqlalchemy import func, insert, update
from sqlalchemy.orm import Session

from app.db.models import DeadLetterJob, IngestionJob

logger = structlog.get_logger(__name__)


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
