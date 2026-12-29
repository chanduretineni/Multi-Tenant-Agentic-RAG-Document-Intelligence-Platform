from __future__ import annotations

import hashlib
import tempfile
from typing import TYPE_CHECKING
from uuid import UUID

import anyio
import structlog
from sqlalchemy import text

from app.api.schemas import UploadResponse
from app.config import get_settings
from app.core.context import ROLE_PATTERN, AuthContext
from app.core.errors import AppError, Forbidden, PayloadTooLarge, UnsupportedMedia
from app.core.hashing import slugify

if TYPE_CHECKING:
    from fastapi import UploadFile
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.storage.s3 import S3Storage

logger = structlog.get_logger(__name__)


async def handle_upload(
    session: AsyncSession,
    storage: S3Storage,
    ctx: AuthContext,
    upload_file: UploadFile,
    allowed_roles_raw: str,
    title: str | None = None,
    request_id: str | None = None,
) -> UploadResponse:
    settings = get_settings()

    # 1. RBAC check: caller role must intersect UPLOAD_ROLES
    if not ctx.roles.intersection(settings.UPLOAD_ROLES):
        raise Forbidden("User role is not authorized for document upload")

    # 2. Validate allowed_roles parameter
    roles_list = [r.strip() for r in allowed_roles_raw.split(",") if r.strip()]
    if not roles_list or not all(ROLE_PATTERN.match(r) for r in roles_list):
        raise AppError(
            code="validation_error",
            http_status=422,
            message="allowed_roles must be a non-empty comma-separated list of valid role names",
        )

    filename = upload_file.filename or "uploaded_file"
    max_bytes = settings.MAX_UPLOAD_MB * 1024 * 1024
    chunk_size = 64 * 1024

    # 3. Read first chunk to inspect magic bytes
    upload_file.file.seek(0)
    first_bytes = upload_file.file.read(1024)
    upload_file.file.seek(0)

    if first_bytes.startswith(b"%PDF-"):
        content_type = "application/pdf"
    elif filename.endswith(".md") or filename.endswith(".markdown"):
        try:
            first_bytes.decode("utf-8")
            content_type = "text/markdown"
        except UnicodeDecodeError:
            raise UnsupportedMedia("Invalid markdown file: content is not valid UTF-8") from None
    else:
        raise UnsupportedMedia("Unsupported file type: only PDF and Markdown are supported")

    # 4. Spool file to temporary storage and compute SHA-256 in one pass
    spool = tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024)
    hasher = hashlib.sha256()
    size_bytes = 0

    try:
        while True:
            chunk = await upload_file.read(chunk_size)
            if not chunk:
                break
            size_bytes += len(chunk)
            if size_bytes > max_bytes:
                raise PayloadTooLarge(
                    f"File size exceeds maximum allowed upload size of {settings.MAX_UPLOAD_MB} MB"
                )
            hasher.update(chunk)
            spool.write(chunk)

        sha256 = hasher.hexdigest()

        # 5. Fast-path SELECT for existing document
        existing = (
            (
                await session.execute(
                    text(
                        "SELECT d.id AS doc_id, d.slug, j.id AS job_id, j.status "
                        "FROM documents d "
                        "JOIN ingestion_jobs j ON j.document_id = d.id "
                        "WHERE d.tenant_id = :t AND d.sha256 = :sha"
                    ),
                    {"t": ctx.tenant_id, "sha": sha256},
                )
            )
            .mappings()
            .first()
        )

        if existing is not None:
            return UploadResponse(
                document_id=UUID(str(existing["doc_id"])),
                job_id=UUID(str(existing["job_id"])),
                slug=str(existing["slug"]),
                status=str(existing["status"]),
                duplicate=True,
            )

        # 6. Upload file to S3
        s3_key = f"{ctx.tenant_id}/{sha256}/{filename}"
        spool.seek(0)
        await anyio.to_thread.run_sync(storage.put_fileobj, s3_key, spool, content_type)

        # 7. Generate slug and handle tenant slug collisions
        base_slug = slugify(filename.rsplit(".", 1)[0])
        existing_slug = (
            await session.execute(
                text("SELECT id FROM documents WHERE tenant_id = :t AND slug = :s"),
                {"t": ctx.tenant_id, "s": base_slug},
            )
        ).scalar()

        doc_slug = base_slug if existing_slug is None else f"{base_slug}-{sha256[:8]}"
        doc_title = title if (title and title.strip()) else filename.rsplit(".", 1)[0]

        # Single transaction: insert document and ingestion_jobs
        insert_doc_sql = text(
            "INSERT INTO documents (tenant_id, slug, title, filename, content_type, "
            "size_bytes, sha256, s3_key, allowed_roles, uploaded_by) "
            "VALUES (:t, :slug, :title, :filename, :ct, :size, :sha, :key, :roles, :sub) "
            "ON CONFLICT (tenant_id, sha256) DO NOTHING "
            "RETURNING id, slug"
        )
        res = (
            (
                await session.execute(
                    insert_doc_sql,
                    {
                        "t": ctx.tenant_id,
                        "slug": doc_slug,
                        "title": doc_title,
                        "filename": filename,
                        "ct": content_type,
                        "size": size_bytes,
                        "sha": sha256,
                        "key": s3_key,
                        "roles": roles_list,
                        "sub": ctx.sub,
                    },
                )
            )
            .mappings()
            .first()
        )

        if res is None:
            # Concurrent race winner inserted the document
            winner = (
                (
                    await session.execute(
                        text(
                            "SELECT d.id AS doc_id, d.slug, j.id AS job_id, j.status "
                            "FROM documents d "
                            "JOIN ingestion_jobs j ON j.document_id = d.id "
                            "WHERE d.tenant_id = :t AND d.sha256 = :sha"
                        ),
                        {"t": ctx.tenant_id, "sha": sha256},
                    )
                )
                .mappings()
                .first()
            )
            if winner is not None:
                return UploadResponse(
                    document_id=UUID(str(winner["doc_id"])),
                    job_id=UUID(str(winner["job_id"])),
                    slug=str(winner["slug"]),
                    status=str(winner["status"]),
                    duplicate=True,
                )
            raise RuntimeError("Failed to resolve concurrent document insertion")

        doc_id = UUID(str(res["id"]))
        doc_slug = str(res["slug"])

        insert_job_sql = text(
            "INSERT INTO ingestion_jobs (tenant_id, document_id, status, request_id) "
            "VALUES (:t, :doc_id, 'PENDING', :req_id) "
            "RETURNING id"
        )
        job_row = (
            (
                await session.execute(
                    insert_job_sql,
                    {"t": ctx.tenant_id, "doc_id": doc_id, "req_id": request_id},
                )
            )
            .mappings()
            .first()
        )

        if job_row is None:
            raise RuntimeError("Failed to insert ingestion job")

        job_id = UUID(str(job_row["id"]))

        await session.commit()

        # 8. Post-commit enqueue
        job_status = "PENDING"
        try:
            from app.worker.celery_app import celery_app

            task_res = celery_app.send_task(
                "ingest_document",
                args=[str(job_id)],
                queue="ingestion",
                headers={"request_id": request_id or ""},
            )
            await session.execute(
                text(
                    "UPDATE ingestion_jobs SET status = 'QUEUED', queued_at = now(), "
                    "celery_task_id = :task_id, updated_at = now() "
                    "WHERE id = :job_id AND status = 'PENDING'"
                ),
                {"job_id": job_id, "task_id": task_res.id},
            )
            await session.commit()
            job_status = "QUEUED"
        except Exception as exc:
            logger.warning("enqueue_failed", job_id=str(job_id), error=str(exc))
            job_status = "PENDING"

        return UploadResponse(
            document_id=doc_id,
            job_id=job_id,
            slug=doc_slug,
            status=job_status,
            duplicate=False,
        )
    finally:
        spool.close()
