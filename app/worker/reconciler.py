"""Beat reconciler: recovers lost enqueues and dead workers (ADR-4). Sync only.

Every sweep locks its candidate rows with `SELECT ... FOR UPDATE SKIP LOCKED LIMIT 100` and
moves them with compare-and-set transitions, so concurrent runs and racing workers are harmless.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db.models import IngestionJob
from app.ingestion.errors import TransientIngestionError
from app.ingestion.pipeline import invalidate_tenant_cache
from app.worker.celery_app import celery_app
from app.worker.dlq import decide_retry_or_dlq
from app.worker.job_state import transition
from app.worker.resources import get_worker_resources

if TYPE_CHECKING:
    from sqlalchemy.orm import InstrumentedAttribute

logger = structlog.get_logger(__name__)

BATCH_LIMIT = 100


class HeartbeatTimeout(TransientIngestionError):
    """A `PROCESSING` job stopped heartbeating (worker died or hung)."""


class LostRetry(TransientIngestionError):
    """A `FAILED` job was never re-queued or dead-lettered (the retrying worker died)."""


def _enqueue(job_id: Any, request_id: str | None) -> str:
    result = celery_app.send_task(
        "ingest_document",
        args=[str(job_id)],
        queue="ingestion",
        headers={"request_id": request_id or ""},
    )
    return str(result.id)


def _lock_stale(
    session: Session,
    status: str,
    column: InstrumentedAttribute[Any],
    stale_s: int,
) -> list[Any]:
    stmt = (
        select(
            IngestionJob.id,
            IngestionJob.tenant_id,
            IngestionJob.attempts,
            IngestionJob.last_error,
            IngestionJob.request_id,
        )
        .where(IngestionJob.status == status, column < func.now() - timedelta(seconds=stale_s))
        .order_by(column)
        .limit(BATCH_LIMIT)
        .with_for_update(skip_locked=True)
    )
    return list(session.execute(stmt).all())


def _sweep_enqueue(
    session_factory: sessionmaker[Session],
    status: str,
    column: InstrumentedAttribute[Any],
    stale_s: int,
) -> int:
    """Sweeps 1-2: re-enqueue `PENDING` / `QUEUED` jobs while holding their row locks.

    The enqueue happens before the CAS so a broker outage leaves `PENDING` rows untouched for
    the next cycle; a worker claiming early simply waits on the row lock we hold.
    """
    moved = 0
    with session_factory() as session:
        for row in _lock_stale(session, status, column, stale_s):
            try:
                task_id = _enqueue(row.id, row.request_id)
            except Exception as exc:
                logger.warning("reconciler_enqueue_failed", job_id=str(row.id), error=str(exc))
                break
            fields: dict[str, Any] = {"queued_at": func.now(), "celery_task_id": task_id}
            if status == "QUEUED":
                fields["reconcile_count"] = IngestionJob.reconcile_count + 1
            if transition(session, row.id, [status], "QUEUED", **fields):
                moved += 1
        session.commit()
    return moved


def _sweep_failing(
    session_factory: sessionmaker[Session],
    status: str,
    column: InstrumentedAttribute[Any],
    stale_s: int,
) -> tuple[int, int]:
    """Sweeps 3-4: stale `PROCESSING` (heartbeat timeout) or stale `FAILED` (lost retry).

    Returns `(requeued, dlq)`. Uses the same `decide_retry_or_dlq` as the task.
    """
    requeued = dlq = 0
    with session_factory() as session:
        for row in _lock_stale(session, status, column, stale_s):
            if status == "PROCESSING":
                if not transition(
                    session, row.id, ["PROCESSING"], "FAILED", last_error="heartbeat_timeout"
                ):
                    session.rollback()
                    continue
                exc: Exception = HeartbeatTimeout("heartbeat_timeout")
            else:
                exc = LostRetry(row.last_error or "failed job was never retried")
            decision = decide_retry_or_dlq(session, row.id, row.attempts, exc, permanent=False)
            if decision == "DLQ":
                dlq += 1
            elif decision == "QUEUED":
                requeued += 1
                try:
                    task_id = _enqueue(row.id, row.request_id)
                except Exception as enqueue_exc:
                    # Stays QUEUED; the stale-QUEUED sweep re-enqueues it later.
                    logger.warning(
                        "reconciler_enqueue_failed", job_id=str(row.id), error=str(enqueue_exc)
                    )
                    break
                transition(session, row.id, ["QUEUED"], "QUEUED", celery_task_id=task_id)
                session.commit()
    return requeued, dlq


def _sweep_cache_invalidation(session_factory: sessionmaker[Session]) -> int:
    """Sweep 5: `COMPLETED` jobs whose tenant cache version was never bumped."""
    done = 0
    with session_factory() as session:
        stmt = (
            select(IngestionJob.id, IngestionJob.tenant_id)
            .where(IngestionJob.status == "COMPLETED", IngestionJob.cache_invalidated_at.is_(None))
            .order_by(IngestionJob.completed_at)
            .limit(BATCH_LIMIT)
            .with_for_update(skip_locked=True)
        )
        for row in session.execute(stmt).all():
            try:
                invalidate_tenant_cache(row.tenant_id)
            except Exception as exc:
                logger.warning(
                    "reconciler_cache_invalidation_failed", job_id=str(row.id), error=str(exc)
                )
                continue
            session.execute(
                update(IngestionJob)
                .where(
                    IngestionJob.id == row.id,
                    IngestionJob.status == "COMPLETED",
                    IngestionJob.cache_invalidated_at.is_(None),
                )
                .values(cache_invalidated_at=func.now())
            )
            done += 1
        session.commit()
    return done


@celery_app.task(name="reconcile_stale_jobs")  # type: ignore[untyped-decorator]
def reconcile_stale_jobs() -> dict[str, int]:
    settings = get_settings()
    session_factory = get_worker_resources().session_factory

    summary: dict[str, int] = {}
    summary["pending_enqueued"] = _sweep_enqueue(
        session_factory, "PENDING", IngestionJob.updated_at, settings.PENDING_STALE_S
    )
    summary["queued_reenqueued"] = _sweep_enqueue(
        session_factory, "QUEUED", IngestionJob.queued_at, settings.QUEUED_STALE_S
    )
    summary["processing_requeued"], summary["processing_dlq"] = _sweep_failing(
        session_factory, "PROCESSING", IngestionJob.heartbeat_at, settings.PROCESSING_STALE_S
    )
    summary["failed_requeued"], summary["failed_dlq"] = _sweep_failing(
        session_factory, "FAILED", IngestionJob.updated_at, settings.FAILED_STALE_S
    )
    summary["cache_invalidated"] = _sweep_cache_invalidation(session_factory)
    logger.info("reconciler_sweep", **summary)
    return summary
