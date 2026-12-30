from __future__ import annotations

import uuid
from collections.abc import Iterator
from unittest.mock import patch

import pytest
import redis as redis_lib
from sqlalchemy import Engine

from app.cache.redis_client import get_sync_redis
from app.config import get_settings
from app.ingestion.pipeline import process_job
from app.worker.reconciler import reconcile_stale_jobs
from app.worker.resources import WorkerResources
from tests.integration.helpers import job_row, seed_job

pytestmark = pytest.mark.integration


@pytest.fixture
def tenant() -> Iterator[str]:
    name = f"inv_{uuid.uuid4().hex[:8]}"
    yield name
    client = get_sync_redis(get_settings())
    for key in client.scan_iter(f"rag:{name}:*"):
        client.delete(key)
    client.close()


@pytest.fixture
def sync_redis() -> Iterator[redis_lib.Redis]:
    client = get_sync_redis(get_settings())
    yield client
    client.close()


def _version(client: redis_lib.Redis, tenant: str) -> int:
    raw = client.get(f"rag:{tenant}:ver")
    return int(raw) if raw is not None else 0  # type: ignore[arg-type]


def test_ingest_completion_bumps_version_and_stamps_job(
    tenant: str, sync_engine: Engine, worker_env: WorkerResources, sync_redis: redis_lib.Redis
) -> None:
    job_id, _ = seed_job(
        sync_engine, worker_env.storage, "sample_policy.md", tenant_id=tenant, status="PROCESSING"
    )
    assert _version(sync_redis, tenant) == 0

    assert process_job(worker_env.session_factory, worker_env.storage, worker_env.embedder, job_id)

    assert _version(sync_redis, tenant) == 1
    assert job_row(sync_engine, job_id)["cache_invalidated_at"] is not None


def test_redis_down_at_completion_leaves_stamp_null_until_reconciler(
    tenant: str, sync_engine: Engine, worker_env: WorkerResources, sync_redis: redis_lib.Redis
) -> None:
    job_id, _ = seed_job(
        sync_engine, worker_env.storage, "sample_policy.md", tenant_id=tenant, status="PROCESSING"
    )
    dead = get_sync_redis(
        get_settings().model_copy(update={"REDIS_CACHE_URL": "redis://127.0.0.1:1/1"})
    )
    with patch("app.cache.invalidation.get_sync_redis", return_value=dead):
        assert process_job(
            worker_env.session_factory, worker_env.storage, worker_env.embedder, job_id
        )

    job = job_row(sync_engine, job_id)
    assert job["status"] == "COMPLETED"  # ingestion itself still succeeded
    assert job["cache_invalidated_at"] is None
    assert _version(sync_redis, tenant) == 0

    summary = reconcile_stale_jobs()

    assert summary["cache_invalidated"] >= 1
    assert _version(sync_redis, tenant) == 1
    assert job_row(sync_engine, job_id)["cache_invalidated_at"] is not None
