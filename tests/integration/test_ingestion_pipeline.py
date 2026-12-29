from __future__ import annotations

import uuid

import pytest
from sqlalchemy import Engine, text

from app.config import get_settings
from app.ingestion.pipeline import process_job
from app.providers.embeddings.mock import MockEmbedder
from app.worker.resources import WorkerResources
from app.worker.tasks import ingest_document
from tests.integration.helpers import chunk_count, job_row, seed_job

pytestmark = pytest.mark.integration


def _claim(engine: Engine, job_id: uuid.UUID) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE ingestion_jobs SET status='PROCESSING', attempts=1, "
                "heartbeat_at = '2000-01-01' WHERE id = :id"
            ),
            {"id": job_id},
        )


class IdleInTxnSpyEmbedder(MockEmbedder):
    """Records open `idle in transaction` sessions on the DB whenever embedding runs."""

    def __init__(self, engine: Engine, dim: int) -> None:
        super().__init__(dim=dim)
        self._engine = engine
        self.open_transactions: list[int] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        with self._engine.connect() as conn:
            self.open_transactions.append(
                int(
                    conn.execute(
                        text(
                            "SELECT count(*) FROM pg_stat_activity WHERE "
                            "datname = current_database() AND pid <> pg_backend_pid() "
                            "AND state LIKE 'idle in transaction%'"
                        )
                    ).scalar_one()
                )
            )
        return super().embed_documents(texts)


def test_pdf_happy_path_writes_embedded_chunks(
    sync_engine: Engine, worker_env: WorkerResources
) -> None:
    dim = get_settings().EMBEDDING_DIM
    spy = IdleInTxnSpyEmbedder(sync_engine, dim)
    job_id, doc_id = seed_job(
        sync_engine,
        worker_env.storage,
        "sample_policy.pdf",
        tenant_id="acme_corp",
        allowed_roles=("employee", "hr_admin"),
        status="PROCESSING",
    )
    _claim(sync_engine, job_id)

    assert process_job(worker_env.session_factory, worker_env.storage, spy, job_id) is True

    assert spy.open_transactions and all(n == 0 for n in spy.open_transactions)
    with sync_engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT tenant_id, allowed_roles, embedding_model, page_start, page_end, "
                    "section_path, content, vector_dims(embedding) AS dim, chunk_index "
                    "FROM chunks WHERE document_id = :d ORDER BY chunk_index"
                ),
                {"d": doc_id},
            )
            .mappings()
            .all()
        )
        doc = (
            conn.execute(
                text("SELECT page_count, embedding_model, ingested_at FROM documents WHERE id=:d"),
                {"d": doc_id},
            )
            .mappings()
            .one()
        )
    assert rows
    assert [r["chunk_index"] for r in rows] == list(range(len(rows)))
    assert all(r["dim"] == dim for r in rows)
    assert all(r["tenant_id"] == "acme_corp" for r in rows)
    assert all(sorted(r["allowed_roles"]) == ["employee", "hr_admin"] for r in rows)
    assert all(r["embedding_model"] == spy.model_name for r in rows)
    pol14 = next(r for r in rows if "POL-SEC-014" in r["content"])
    pol19 = next(r for r in rows if "POL-SEC-019" in r["content"])
    assert (pol14["page_start"], pol14["page_end"]) == (1, 1)
    assert (pol19["page_start"], pol19["page_end"]) == (3, 3)
    assert pol14["section_path"] == "Information Security Policy > 2. Password Rotation"
    assert doc["page_count"] == 3
    assert doc["embedding_model"] == spy.model_name
    assert doc["ingested_at"] is not None

    job = job_row(sync_engine, job_id)
    assert job["status"] == "COMPLETED"
    assert job["completed_at"] is not None
    assert job["cache_invalidated_at"] is not None
    assert job["heartbeat_at"].year > 2000  # type: ignore[attr-defined]


def test_markdown_happy_path_uses_page_one(
    sync_engine: Engine, worker_env: WorkerResources
) -> None:
    job_id, doc_id = seed_job(
        sync_engine, worker_env.storage, "sample_policy.md", status="PROCESSING"
    )
    assert process_job(worker_env.session_factory, worker_env.storage, worker_env.embedder, job_id)
    with sync_engine.connect() as conn:
        pages = conn.execute(
            text("SELECT DISTINCT page_start, page_end FROM chunks WHERE document_id = :d"),
            {"d": doc_id},
        ).all()
    assert [tuple(p) for p in pages] == [(1, 1)]


def test_reprocessing_replaces_chunks_without_duplicates(
    sync_engine: Engine, worker_env: WorkerResources
) -> None:
    job_id, doc_id = seed_job(
        sync_engine, worker_env.storage, "sample_policy.pdf", status="PROCESSING"
    )
    assert process_job(worker_env.session_factory, worker_env.storage, worker_env.embedder, job_id)
    first = chunk_count(sync_engine, doc_id)
    assert first > 0

    with sync_engine.begin() as conn:
        conn.execute(
            text("UPDATE ingestion_jobs SET status='PROCESSING' WHERE id=:i"), {"i": job_id}
        )
    assert process_job(worker_env.session_factory, worker_env.storage, worker_env.embedder, job_id)

    assert chunk_count(sync_engine, doc_id) == first
    with sync_engine.connect() as conn:
        distinct = conn.execute(
            text("SELECT count(DISTINCT chunk_index) FROM chunks WHERE document_id=:d"),
            {"d": doc_id},
        ).scalar_one()
    assert distinct == first


def test_completion_cas_lost_writes_nothing(
    sync_engine: Engine, worker_env: WorkerResources
) -> None:
    job_id, doc_id = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf", status="FAILED")
    assert not process_job(
        worker_env.session_factory, worker_env.storage, worker_env.embedder, job_id
    )
    assert chunk_count(sync_engine, doc_id) == 0
    assert job_row(sync_engine, job_id)["status"] == "FAILED"


def test_task_happy_path_claims_once_and_completes(
    sync_engine: Engine, worker_env: WorkerResources
) -> None:
    job_id, doc_id = seed_job(sync_engine, worker_env.storage, "sample_policy.pdf")

    result = ingest_document.apply(args=[str(job_id)]).get()

    assert result == "COMPLETED"
    job = job_row(sync_engine, job_id)
    assert (job["status"], job["attempts"]) == ("COMPLETED", 1)
    assert job["started_at"] is not None
    assert chunk_count(sync_engine, doc_id) > 0
