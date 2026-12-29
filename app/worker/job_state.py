"""Compare-and-set job state transitions (01 §4.4). Sync only; callers own the commit."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import CursorResult, func, update
from sqlalchemy.orm import Session

from app.db.models import IngestionJob


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    tenant_id: str
    document_id: uuid.UUID
    attempts: int


def transition(
    session: Session,
    job_id: uuid.UUID,
    from_states: Iterable[str],
    to_state: str,
    **fields: Any,
) -> bool:
    """CAS `UPDATE ... WHERE id=:id AND status IN from_states`; True if the row moved."""
    result = session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id, IngestionJob.status.in_(list(from_states)))
        .values(status=to_state, updated_at=func.now(), **fields)
    )
    return cast("CursorResult[Any]", result).rowcount == 1


def claim_job(session: Session, job_id: uuid.UUID) -> ClaimedJob | None:
    """`QUEUED -> PROCESSING`; returns None when another delivery already claimed the job."""
    row = session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id, IngestionJob.status == "QUEUED")
        .values(
            status="PROCESSING",
            started_at=func.now(),
            heartbeat_at=func.now(),
            attempts=IngestionJob.attempts + 1,
            updated_at=func.now(),
        )
        .returning(
            IngestionJob.id,
            IngestionJob.tenant_id,
            IngestionJob.document_id,
            IngestionJob.attempts,
        )
    ).one_or_none()
    if row is None:
        return None
    return ClaimedJob(
        id=row.id, tenant_id=row.tenant_id, document_id=row.document_id, attempts=row.attempts
    )


def heartbeat(session: Session, job_id: uuid.UUID) -> None:
    session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id, IngestionJob.status == "PROCESSING")
        .values(heartbeat_at=func.now())
    )
