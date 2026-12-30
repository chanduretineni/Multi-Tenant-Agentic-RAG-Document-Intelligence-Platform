from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_storage, rate_limit
from app.api.schemas import DocumentOut, UploadResponse
from app.auth.deps import require_auth
from app.core.context import AuthContext
from app.core.errors import NotFound
from app.db.session_async import get_session
from app.storage.s3 import S3Storage

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post(
    "",
    response_model=UploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit("RATE_COST_UPLOAD"))],
)
async def upload_document(
    request: Request,
    response: Response,
    file: Annotated[UploadFile, File()],
    allowed_roles: Annotated[str, Form()],
    title: Annotated[str | None, Form()] = None,
    ctx: AuthContext = Depends(require_auth),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    storage: S3Storage = Depends(get_storage),  # noqa: B008
) -> UploadResponse:
    from app.ingestion.upload_service import handle_upload

    request_id = getattr(request.state, "request_id", None)
    result = await handle_upload(
        session=session,
        storage=storage,
        ctx=ctx,
        upload_file=file,
        allowed_roles_raw=allowed_roles,
        title=title,
        request_id=request_id,
    )
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    else:
        response.status_code = status.HTTP_202_ACCEPTED
    return result


@router.get("", response_model=list[DocumentOut])
async def list_documents(
    ctx: AuthContext = Depends(require_auth),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[DocumentOut]:
    roles_list = list(ctx.roles)
    query = text(
        "SELECT id, tenant_id, slug, title, filename, content_type, size_bytes, "
        "sha256, allowed_roles, uploaded_by, page_count, embedding_model, "
        "ingested_at, created_at "
        "FROM documents "
        "WHERE tenant_id = :t AND allowed_roles && :roles "
        "ORDER BY created_at DESC"
    )
    result = await session.execute(query, {"t": ctx.tenant_id, "roles": roles_list})
    rows: list[dict[str, Any]] = [dict(row) for row in result.mappings().all()]
    return [DocumentOut.model_validate(r) for r in rows]


@router.get("/{document_id}", response_model=DocumentOut)
async def get_document(
    document_id: UUID,
    ctx: AuthContext = Depends(require_auth),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> DocumentOut:
    roles_list = list(ctx.roles)
    query = text(
        "SELECT id, tenant_id, slug, title, filename, content_type, size_bytes, "
        "sha256, allowed_roles, uploaded_by, page_count, embedding_model, "
        "ingested_at, created_at "
        "FROM documents "
        "WHERE id = :id AND tenant_id = :t AND allowed_roles && :roles"
    )
    row = (
        (await session.execute(query, {"id": document_id, "t": ctx.tenant_id, "roles": roles_list}))
        .mappings()
        .first()
    )

    if not row:
        raise NotFound("Document not found")

    return DocumentOut.model_validate(dict(row))
