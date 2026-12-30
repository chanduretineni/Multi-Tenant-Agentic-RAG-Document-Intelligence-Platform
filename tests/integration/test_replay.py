from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import httpx
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.auth.jwt_auth import issue_jwt
from app.config import get_settings
from app.main import create_app
from app.worker.resources import WorkerResources
from app.worker.tasks import ingest_document
from tests.integration.helpers import job_row, seed_job

pytestmark = pytest.mark.integration

SEND_TASK = "app.worker.celery_app.celery_app.send_task"


def _token(tenant_id: str, sub: str, roles: list[str]) -> dict[str, str]:
    jwt = issue_jwt(
        tenant_id=tenant_id, sub=sub, roles=roles, ttl_minutes=60, settings=get_settings()
    )
    return {"Authorization": f"Bearer {jwt}"}


@asynccontextmanager
async def _client(async_engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        yield client


@pytest.fixture
def send_task() -> Iterator[MagicMock]:
    with patch(SEND_TASK, return_value=MagicMock(id="task-1")) as mock:
        yield mock


def _add_dlq_row(engine: Engine, job_id: uuid.UUID, tenant_id: str = "acme_corp") -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO dead_letter_jobs (job_id, tenant_id, document_id, error_class, "
                "error_message, attempts) SELECT id, tenant_id, document_id, 'CorruptDocument', "
                "'bad', 1 FROM ingestion_jobs WHERE id = :j"
            ),
            {"j": job_id},
        )
        conn.execute(
            text("UPDATE ingestion_jobs SET attempts = 1, last_error = 'boom' WHERE id = :j"),
            {"j": job_id},
        )


def _dlq_rows(engine: Engine, job_id: uuid.UUID) -> list[dict[str, object]]:
    with engine.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT replayed_at, replayed_by FROM dead_letter_jobs "
                    "WHERE job_id = :j ORDER BY failed_at"
                ),
                {"j": job_id},
            ).mappings()
        ]


@pytest.mark.asyncio
async def test_replay_requeues_dlq_job_and_stamps_dlq_row(
    sync_engine: Engine,
    async_engine: AsyncEngine,
    worker_env: WorkerResources,
    send_task: MagicMock,
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf", status="DLQ")
    _add_dlq_row(sync_engine, job_id)

    async with _client(async_engine) as client:
        res = await client.post(
            f"/api/v1/jobs/{job_id}/replay", headers=_token("acme_corp", "carol", ["legal"])
        )
        assert res.status_code == 202
        assert res.json() == {"job_id": str(job_id), "status": "PENDING"}

        status = await client.get(
            f"/api/v1/jobs/{job_id}", headers=_token("acme_corp", "carol", ["employee"])
        )
    assert status.status_code == 200
    body = status.json()
    assert (body["status"], body["attempts"], body["last_error"]) == ("QUEUED", 0, None)

    send_task.assert_called_once()
    assert send_task.call_args.kwargs["args"] == [str(job_id)]
    job = job_row(sync_engine, job_id)
    assert job["celery_task_id"] == "task-1"
    (dlq,) = _dlq_rows(sync_engine, job_id)
    assert dlq["replayed_by"] == "carol"
    assert dlq["replayed_at"] is not None


@pytest.mark.asyncio
async def test_replay_other_tenant_is_404_and_employee_is_403(
    sync_engine: Engine,
    async_engine: AsyncEngine,
    worker_env: WorkerResources,
    send_task: MagicMock,
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf", status="DLQ")
    _add_dlq_row(sync_engine, job_id)

    async with _client(async_engine) as client:
        other = await client.post(
            f"/api/v1/jobs/{job_id}/replay", headers=_token("globex", "dan", ["legal"])
        )
        employee = await client.post(
            f"/api/v1/jobs/{job_id}/replay", headers=_token("acme_corp", "eve", ["employee"])
        )
        other_get = await client.get(
            f"/api/v1/jobs/{job_id}", headers=_token("globex", "dan", ["legal"])
        )

    assert other.status_code == 404
    assert other.json()["error"]["code"] == "not_found"
    assert employee.status_code == 403
    assert other_get.status_code == 404
    send_task.assert_not_called()
    assert job_row(sync_engine, job_id)["status"] == "DLQ"


@pytest.mark.asyncio
async def test_replay_non_dlq_and_double_replay_are_409(
    sync_engine: Engine,
    async_engine: AsyncEngine,
    worker_env: WorkerResources,
    send_task: MagicMock,
) -> None:
    completed, _ = seed_job(
        sync_engine, worker_env.storage, "sample_policy.pdf", status="COMPLETED"
    )
    dlq_job, _ = seed_job(sync_engine, worker_env.storage, "other.pdf", status="DLQ")
    _add_dlq_row(sync_engine, dlq_job)
    headers = _token("acme_corp", "carol", ["legal"])

    async with _client(async_engine) as client:
        not_dlq = await client.post(f"/api/v1/jobs/{completed}/replay", headers=headers)
        first = await client.post(f"/api/v1/jobs/{dlq_job}/replay", headers=headers)
        second = await client.post(f"/api/v1/jobs/{dlq_job}/replay", headers=headers)

    assert not_dlq.status_code == 409
    assert not_dlq.json()["error"]["code"] == "conflict"
    assert first.status_code == 202
    assert second.status_code == 409
    assert send_task.call_count == 1


@pytest.mark.asyncio
async def test_replay_with_broker_down_leaves_job_pending(
    sync_engine: Engine, async_engine: AsyncEngine, worker_env: WorkerResources
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf", status="DLQ")
    _add_dlq_row(sync_engine, job_id)

    with patch(SEND_TASK, side_effect=RuntimeError("Redis down")):
        async with _client(async_engine) as client:
            res = await client.post(
                f"/api/v1/jobs/{job_id}/replay", headers=_token("acme_corp", "carol", ["legal"])
            )

    assert res.status_code == 202
    job = job_row(sync_engine, job_id)
    assert (job["status"], job["attempts"], job["last_error"]) == ("PENDING", 0, None)


@pytest.mark.asyncio
async def test_replay_of_corrupt_file_lands_in_dlq_again(
    sync_engine: Engine,
    async_engine: AsyncEngine,
    worker_env: WorkerResources,
    send_task: MagicMock,
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "corrupt.pdf", status="DLQ")
    _add_dlq_row(sync_engine, job_id)

    async with _client(async_engine) as client:
        res = await client.post(
            f"/api/v1/jobs/{job_id}/replay", headers=_token("acme_corp", "carol", ["legal"])
        )
    assert res.status_code == 202
    assert job_row(sync_engine, job_id)["status"] == "QUEUED"

    # simulate the worker consuming the re-enqueued message
    assert ingest_document.apply(args=[str(job_id)]).get() == "DLQ"

    job = job_row(sync_engine, job_id)
    assert (job["status"], job["attempts"]) == ("DLQ", 1)
    first, second = _dlq_rows(sync_engine, job_id)
    assert first["replayed_by"] == "carol"
    assert second["replayed_at"] is None
