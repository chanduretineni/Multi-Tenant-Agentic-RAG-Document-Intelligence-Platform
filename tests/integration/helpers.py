from __future__ import annotations

import hashlib
import io
import uuid
from pathlib import Path

from sqlalchemy import Engine, text

from app.storage.s3 import S3Storage

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
_CONTENT_TYPES = {".pdf": "application/pdf", ".md": "text/markdown"}


def seed_job(
    engine: Engine,
    storage: S3Storage,
    fixture: str,
    *,
    tenant_id: str = "acme_corp",
    allowed_roles: tuple[str, ...] = ("employee", "hr_admin"),
    status: str = "QUEUED",
    title: str = "Sample Policy",
) -> tuple[uuid.UUID, uuid.UUID]:
    """Upload a fixture to MinIO and insert document + job rows. Returns (job_id, document_id)."""
    data = (FIXTURES_DIR / fixture).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    key = f"{tenant_id}/{sha}/{fixture}"
    storage.put_fileobj(key, io.BytesIO(data), _CONTENT_TYPES[Path(fixture).suffix])
    doc_id, job_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name) VALUES (:t, :t) ON CONFLICT (id) DO NOTHING"),
            {"t": tenant_id},
        )
        conn.execute(
            text(
                "INSERT INTO documents (id, tenant_id, slug, title, filename, content_type, "
                "size_bytes, sha256, s3_key, allowed_roles, uploaded_by) VALUES "
                "(:id, :t, :slug, :title, :fn, :ct, :size, :sha, :key, :roles, 'alice')"
            ),
            {
                "id": doc_id,
                "t": tenant_id,
                "slug": f"doc-{doc_id.hex[:8]}",
                "title": title,
                "fn": fixture,
                "ct": _CONTENT_TYPES[Path(fixture).suffix],
                "size": len(data),
                "sha": sha,
                "key": key,
                "roles": list(allowed_roles),
            },
        )
        conn.execute(
            text(
                "INSERT INTO ingestion_jobs (id, tenant_id, document_id, status, queued_at) "
                "VALUES (:id, :t, :doc, :status, now())"
            ),
            {"id": job_id, "t": tenant_id, "doc": doc_id, "status": status},
        )
    return job_id, doc_id


def job_row(engine: Engine, job_id: uuid.UUID) -> dict[str, object]:
    with engine.connect() as conn:
        row = (
            conn.execute(text("SELECT * FROM ingestion_jobs WHERE id = :id"), {"id": job_id})
            .mappings()
            .one()
        )
        return dict(row)


def chunk_count(engine: Engine, document_id: uuid.UUID) -> int:
    with engine.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM chunks WHERE document_id = :d"), {"d": document_id}
            ).scalar_one()
        )
