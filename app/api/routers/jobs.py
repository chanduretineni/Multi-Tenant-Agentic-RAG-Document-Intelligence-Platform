from __future__ import annotations

from typing import Any
from uuid import UUID

import anyio
import structlog
from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import JobOut, ReplayResponse
from app.auth.deps import require_auth
from app.config import get_settings
from app.core.context import AuthContext
from app.core.errors import Conflict, Forbidden, NotFound
from app.db.session_async import get_session

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/{job_id}", response_model=JobOut)
async def get_job(
    job_id: UUID,
    ctx: AuthContext = Depends(require_auth),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> JobOut:
    row = (
        (
            await session.execute(
                text(
                    "SELECT id AS job_id, document_id, status, attempts, last_error, "
                    "created_at, updated_at, completed_at FROM ingestion_jobs "
                    "WHERE id = :id AND tenant_id = :t"
                ),
                {"id": job_id, "t": ctx.tenant_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFound("Job not found")
    return JobOut.model_validate(dict(row))


@router.post(
    "/{job_id}/replay", response_model=ReplayResponse, status_code=status.HTTP_202_ACCEPTED
)
async def replay_job(
    job_id: UUID,
    request: Request,
    ctx: AuthContext = Depends(require_auth),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ReplayResponse:
    if not ctx.roles.intersection(get_settings().UPLOAD_ROLES):
        raise Forbidden("User role is not authorized to replay jobs")

    exists = (
        await session.execute(
            text("SELECT 1 FROM ingestion_jobs WHERE id = :id AND tenant_id = :t"),
            {"id": job_id, "t": ctx.tenant_id},
        )
    ).first()
    if exists is None:
        raise NotFound("Job not found")

    # One transaction: CAS DLQ -> PENDING and stamp the latest dead_letter_jobs row.
    moved = (
        await session.execute(
            text(
                "UPDATE ingestion_jobs SET status = 'PENDING', attempts = 0, last_error = NULL, "
                "updated_at = now() WHERE id = :id AND tenant_id = :t AND status = 'DLQ' "
                "RETURNING request_id"
            ),
            {"id": job_id, "t": ctx.tenant_id},
        )
    ).first()
    if moved is None:
        await session.rollback()
        raise Conflict("Only jobs in DLQ can be replayed")
    await session.execute(
        text(
            "UPDATE dead_letter_jobs SET replayed_at = now(), replayed_by = :sub WHERE id = ("
            "SELECT id FROM dead_letter_jobs WHERE job_id = :id ORDER BY failed_at DESC LIMIT 1)"
        ),
        {"id": job_id, "sub": ctx.sub},
    )
    await session.commit()

    # Post-commit enqueue; on broker failure the job stays PENDING for the reconciler.
    request_id: Any = getattr(request.state, "request_id", None)
    try:
        from app.worker.celery_app import celery_app

        task_res = await anyio.to_thread.run_sync(
            lambda: celery_app.send_task(
                "ingest_document",
                args=[str(job_id)],
                queue="ingestion",
                headers={"request_id": request_id or ""},
            )
        )
        await session.execute(
            text(
                "UPDATE ingestion_jobs SET status = 'QUEUED', queued_at = now(), "
                "celery_task_id = :task_id, updated_at = now() "
                "WHERE id = :id AND status = 'PENDING'"
            ),
            {"id": job_id, "task_id": str(task_res.id)},
        )
        await session.commit()
    except Exception as exc:
        logger.warning("enqueue_failed", job_id=str(job_id), error=str(exc))

    return ReplayResponse(job_id=job_id, status="PENDING")
