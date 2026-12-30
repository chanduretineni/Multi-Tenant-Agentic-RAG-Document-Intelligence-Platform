from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import Engine, text

from app.config import get_settings
from app.worker.reconciler import reconcile_stale_jobs
from app.worker.resources import WorkerResources
from tests.integration.helpers import job_row, seed_job

pytestmark = pytest.mark.integration

SEND_TASK = "app.worker.celery_app.celery_app.send_task"
OLD = "now() - interval '2 days'"


@pytest.fixture
def send_task() -> Iterator[MagicMock]:
    with patch(SEND_TASK, return_value=MagicMock(id="task-1")) as mock:
        yield mock


def _set(engine: Engine, job_id: uuid.UUID, **columns: Any) -> None:
    """Set job columns; string values starting with 'now()' are SQL expressions."""
    assignments = ", ".join(
        f"{col} = {val}" if isinstance(val, str) and val.startswith("now()") else f"{col} = :{col}"
        for col, val in columns.items()
    )
    params = {
        c: v for c, v in columns.items() if not (isinstance(v, str) and v.startswith("now()"))
    }
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE ingestion_jobs SET {assignments} WHERE id = :job_id"),  # noqa: S608
            {**params, "job_id": job_id},
        )


def _dlq_count(engine: Engine, job_id: uuid.UUID) -> int:
    with engine.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM dead_letter_jobs WHERE job_id = :j"), {"j": job_id}
            ).scalar_one()
        )


def test_stale_pending_is_enqueued_and_queued(
    sync_engine: Engine, worker_env: WorkerResources, send_task: MagicMock
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="PENDING")
    _set(sync_engine, job_id, created_at=OLD, updated_at=OLD)

    summary = reconcile_stale_jobs()

    assert summary["pending_enqueued"] == 1
    send_task.assert_called_once()
    assert send_task.call_args.kwargs["args"] == [str(job_id)]
    job = job_row(sync_engine, job_id)
    assert job["status"] == "QUEUED"
    assert job["celery_task_id"] == "task-1"
    assert job["queued_at"] is not None


def test_fresh_pending_is_untouched(
    sync_engine: Engine, worker_env: WorkerResources, send_task: MagicMock
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="PENDING")

    reconcile_stale_jobs()

    send_task.assert_not_called()
    assert job_row(sync_engine, job_id)["status"] == "PENDING"


def test_broker_down_leaves_pending_for_next_cycle(
    sync_engine: Engine, worker_env: WorkerResources
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="PENDING")
    _set(sync_engine, job_id, updated_at=OLD)

    with patch(SEND_TASK, side_effect=RuntimeError("Redis down")):
        summary = reconcile_stale_jobs()
    assert summary["pending_enqueued"] == 0
    assert job_row(sync_engine, job_id)["status"] == "PENDING"

    with patch(SEND_TASK, return_value=MagicMock(id="task-2")):
        assert reconcile_stale_jobs()["pending_enqueued"] == 1
    assert job_row(sync_engine, job_id)["status"] == "QUEUED"


def test_stale_queued_is_reenqueued_and_counted(
    sync_engine: Engine, worker_env: WorkerResources, send_task: MagicMock
) -> None:
    stale, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="QUEUED")
    fresh, _ = seed_job(sync_engine, worker_env.storage, "other.pdf", status="QUEUED")
    _set(sync_engine, stale, queued_at=OLD)

    summary = reconcile_stale_jobs()

    assert summary["queued_reenqueued"] == 1
    send_task.assert_called_once()
    assert send_task.call_args.kwargs["args"] == [str(stale)]
    job = job_row(sync_engine, stale)
    assert (job["status"], job["reconcile_count"]) == ("QUEUED", 1)
    assert job_row(sync_engine, fresh)["reconcile_count"] == 0


def test_stale_processing_is_failed_then_requeued(
    sync_engine: Engine, worker_env: WorkerResources, send_task: MagicMock
) -> None:
    stale, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="PROCESSING")
    live, _ = seed_job(sync_engine, worker_env.storage, "other.pdf", status="PROCESSING")
    _set(sync_engine, stale, attempts=1, heartbeat_at=OLD)
    _set(sync_engine, live, attempts=1, heartbeat_at="now()")

    summary = reconcile_stale_jobs()

    assert (summary["processing_requeued"], summary["processing_dlq"]) == (1, 0)
    send_task.assert_called_once()
    job = job_row(sync_engine, stale)
    assert (job["status"], job["last_error"]) == ("QUEUED", "heartbeat_timeout")
    assert job_row(sync_engine, live)["status"] == "PROCESSING"
    assert _dlq_count(sync_engine, stale) == 0


def test_stale_processing_with_exhausted_attempts_goes_to_dlq(
    sync_engine: Engine, worker_env: WorkerResources, send_task: MagicMock
) -> None:
    max_attempts = get_settings().INGEST_MAX_RETRIES + 1
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="PROCESSING")
    _set(sync_engine, job_id, attempts=max_attempts, heartbeat_at=OLD)

    summary = reconcile_stale_jobs()

    assert (summary["processing_requeued"], summary["processing_dlq"]) == (0, 1)
    send_task.assert_not_called()
    job = job_row(sync_engine, job_id)
    assert (job["status"], job["last_error"]) == ("DLQ", "heartbeat_timeout")
    with sync_engine.connect() as conn:
        dlq = (
            conn.execute(
                text("SELECT error_class, attempts FROM dead_letter_jobs WHERE job_id = :j"),
                {"j": job_id},
            )
            .mappings()
            .one()
        )
    assert (dlq["error_class"], dlq["attempts"]) == ("HeartbeatTimeout", max_attempts)


def test_stale_failed_is_requeued_or_dead_lettered(
    sync_engine: Engine, worker_env: WorkerResources, send_task: MagicMock
) -> None:
    retry, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="FAILED")
    dead, _ = seed_job(sync_engine, worker_env.storage, "other.pdf", status="FAILED")
    _set(sync_engine, retry, attempts=2, updated_at=OLD, last_error="'boom'")
    _set(
        sync_engine,
        dead,
        attempts=get_settings().INGEST_MAX_RETRIES + 1,
        updated_at=OLD,
        last_error="'boom'",
    )

    summary = reconcile_stale_jobs()

    assert (summary["failed_requeued"], summary["failed_dlq"]) == (1, 1)
    assert send_task.call_count == 1
    assert send_task.call_args.kwargs["args"] == [str(retry)]
    assert job_row(sync_engine, retry)["status"] == "QUEUED"
    assert job_row(sync_engine, dead)["status"] == "DLQ"
    assert _dlq_count(sync_engine, dead) == 1


def test_concurrent_reconcilers_do_not_double_enqueue(
    sync_engine: Engine, worker_env: WorkerResources
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="PENDING")
    _set(sync_engine, job_id, updated_at=OLD)
    barrier = threading.Barrier(2)

    def slow_send(*args: Any, **kwargs: Any) -> MagicMock:
        time.sleep(0.5)  # keep the first run's row lock held while the second one runs
        return MagicMock(id="task-1")

    def run() -> dict[str, int]:
        barrier.wait()
        return reconcile_stale_jobs()  # type: ignore[no-any-return]

    with patch(SEND_TASK, side_effect=slow_send) as send_task:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [f.result() for f in [pool.submit(run), pool.submit(run)]]

    assert send_task.call_count == 1
    assert sorted(r["pending_enqueued"] for r in results) == [0, 1]
    assert job_row(sync_engine, job_id)["status"] == "QUEUED"


def test_completed_without_cache_invalidation_is_stamped(
    sync_engine: Engine, worker_env: WorkerResources, send_task: MagicMock
) -> None:
    pending, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="COMPLETED")
    done, _ = seed_job(sync_engine, worker_env.storage, "other.pdf", status="COMPLETED")
    _set(sync_engine, pending, completed_at="now()")
    _set(sync_engine, done, completed_at="now()", cache_invalidated_at="now()")

    with patch("app.worker.reconciler.invalidate_tenant_cache") as invalidate:
        summary = reconcile_stale_jobs()
        assert summary["cache_invalidated"] == 1
        invalidate.assert_called_once_with("acme_corp")
        assert job_row(sync_engine, pending)["cache_invalidated_at"] is not None

        assert reconcile_stale_jobs()["cache_invalidated"] == 0
        invalidate.assert_called_once()


def test_failed_cache_invalidation_leaves_stamp_null(
    sync_engine: Engine, worker_env: WorkerResources, send_task: MagicMock
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.md", status="COMPLETED")

    with patch(
        "app.worker.reconciler.invalidate_tenant_cache", side_effect=RuntimeError("redis down")
    ):
        assert reconcile_stale_jobs()["cache_invalidated"] == 0
    assert job_row(sync_engine, job_id)["cache_invalidated_at"] is None
