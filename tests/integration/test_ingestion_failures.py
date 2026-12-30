from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch

import pytest
from celery.app.task import Task  # type: ignore[import-untyped]
from sqlalchemy import Engine, text

from app.config import get_settings
from app.providers.embeddings.mock import MockEmbedder
from app.providers.errors import PermanentProviderError, TransientProviderError
from app.worker.resources import WorkerResources
from app.worker.tasks import ingest_document
from tests.integration.helpers import chunk_count, job_row, seed_job

pytestmark = pytest.mark.integration


class FlakyEmbedder(MockEmbedder):
    def __init__(self, dim: int, error: Exception, fail_times: int | None, delay_s: float = 0.0):
        super().__init__(dim=dim)
        self.error = error
        self.fail_times = fail_times  # None = always fail
        self.delay_s = delay_s
        self.calls = 0
        self._lock = threading.Lock()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            self.calls += 1
            should_fail = self.fail_times is None or self.calls <= self.fail_times
        if should_fail:
            raise self.error
        time.sleep(self.delay_s)
        return super().embed_documents(texts)


@pytest.fixture
def retry_countdowns() -> Iterator[list[float]]:
    """Record the `countdown` passed to every Task.retry call (eager apply ignores the delay)."""
    countdowns: list[float] = []
    original = Task.retry

    def spy(self: Any, *args: Any, **kwargs: Any) -> Any:
        countdowns.append(kwargs["countdown"])
        return original(self, *args, **kwargs)

    with patch.object(Task, "retry", spy):
        yield countdowns


def _dlq_rows(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                text("SELECT job_id, error_class, attempts, traceback FROM dead_letter_jobs")
            ).mappings()
        ]


@pytest.mark.parametrize(
    ("fixture", "error_class"),
    [("corrupt.pdf", "CorruptDocument"), ("image_only.pdf", "NoExtractableText")],
)
def test_permanent_document_errors_go_straight_to_dlq(
    sync_engine: Engine,
    worker_env: WorkerResources,
    retry_countdowns: list[float],
    fixture: str,
    error_class: str,
) -> None:
    job_id, doc_id = seed_job(sync_engine, worker_env.storage, fixture)

    assert ingest_document.apply(args=[str(job_id)]).get() == "DLQ"

    job = job_row(sync_engine, job_id)
    assert (job["status"], job["attempts"]) == ("DLQ", 1)
    assert error_class in str(job["last_error"])
    (dlq,) = _dlq_rows(sync_engine)
    assert (dlq["job_id"], dlq["error_class"], dlq["attempts"]) == (job_id, error_class, 1)
    assert dlq["traceback"]
    assert retry_countdowns == []
    assert chunk_count(sync_engine, doc_id) == 0


def test_permanent_provider_error_goes_straight_to_dlq(
    sync_engine: Engine, worker_env: WorkerResources, retry_countdowns: list[float]
) -> None:
    worker_env.embedder = FlakyEmbedder(
        get_settings().EMBEDDING_DIM, PermanentProviderError("bad request"), fail_times=None
    )
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf")

    assert ingest_document.apply(args=[str(job_id)]).get() == "DLQ"

    assert (job_row(sync_engine, job_id)["attempts"]) == 1
    assert [r["error_class"] for r in _dlq_rows(sync_engine)] == ["PermanentProviderError"]
    assert retry_countdowns == []


def test_transient_errors_retry_with_increasing_backoff_then_dlq(
    sync_engine: Engine, worker_env: WorkerResources, retry_countdowns: list[float]
) -> None:
    max_retries = get_settings().INGEST_MAX_RETRIES
    embedder = FlakyEmbedder(
        get_settings().EMBEDDING_DIM, TransientProviderError("rate limited"), fail_times=None
    )
    worker_env.embedder = embedder
    job_id, doc_id = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf")

    ingest_document.apply(args=[str(job_id)])

    assert len(retry_countdowns) == max_retries
    assert all(b > a for a, b in zip(retry_countdowns, retry_countdowns[1:], strict=False))
    base = get_settings().INGEST_BACKOFF_BASE_S
    for n, countdown in enumerate(retry_countdowns):
        assert 0.8 * base * 2**n <= countdown <= 1.2 * base * 2**n
    job = job_row(sync_engine, job_id)
    assert (job["status"], job["attempts"]) == ("DLQ", max_retries + 1)
    (dlq,) = _dlq_rows(sync_engine)
    assert (dlq["error_class"], dlq["attempts"]) == ("TransientProviderError", max_retries + 1)
    assert embedder.calls == max_retries + 1
    assert chunk_count(sync_engine, doc_id) == 0


def test_transient_error_then_success_completes(
    sync_engine: Engine, worker_env: WorkerResources, retry_countdowns: list[float]
) -> None:
    worker_env.embedder = FlakyEmbedder(
        get_settings().EMBEDDING_DIM, TransientProviderError("blip"), fail_times=2
    )
    job_id, doc_id = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf")

    ingest_document.apply(args=[str(job_id)])

    job = job_row(sync_engine, job_id)
    assert (job["status"], job["attempts"]) == ("COMPLETED", 3)
    assert len(retry_countdowns) == 2
    assert chunk_count(sync_engine, doc_id) > 0
    assert _dlq_rows(sync_engine) == []


def test_missing_s3_object_is_permanent(
    sync_engine: Engine, worker_env: WorkerResources, retry_countdowns: list[float]
) -> None:
    job_id, _ = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf")
    with sync_engine.begin() as conn:
        conn.execute(text("UPDATE documents SET s3_key = 'acme_corp/missing/none.pdf'"))

    assert ingest_document.apply(args=[str(job_id)]).get() == "DLQ"

    assert [r["error_class"] for r in _dlq_rows(sync_engine)] == ["NoSuchKey"]
    assert retry_countdowns == []


def test_concurrent_duplicate_delivery_processes_once(
    sync_engine: Engine, worker_env: WorkerResources
) -> None:
    embedder = FlakyEmbedder(
        get_settings().EMBEDDING_DIM, TransientProviderError("unused"), fail_times=0, delay_s=0.8
    )
    worker_env.embedder = embedder
    job_id, doc_id = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf")
    barrier = threading.Barrier(2)

    def deliver() -> str:
        barrier.wait()
        return str(ingest_document.apply(args=[str(job_id)]).get())

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(f.result() for f in [pool.submit(deliver), pool.submit(deliver)])

    assert results == ["COMPLETED", "skipped"]
    job = job_row(sync_engine, job_id)
    assert (job["status"], job["attempts"]) == ("COMPLETED", 1)
    baseline = chunk_count(sync_engine, doc_id)
    assert baseline > 0
    assert embedder.calls >= 1

    # a late duplicate delivery after completion is also a no-op
    assert ingest_document.apply(args=[str(job_id)]).get() == "skipped"
    assert chunk_count(sync_engine, doc_id) == baseline
    assert job_row(sync_engine, job_id)["attempts"] == 1


def test_unknown_job_id_is_a_noop(worker_env: WorkerResources) -> None:
    assert ingest_document.apply(args=[str(uuid.uuid4())]).get() == "skipped"
