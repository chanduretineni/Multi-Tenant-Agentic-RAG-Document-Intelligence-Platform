from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class UploadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    job_id: UUID
    slug: str
    status: str
    duplicate: bool


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: str
    slug: str
    title: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    allowed_roles: list[str]
    uploaded_by: str
    page_count: int | None = None
    embedding_model: str | None = None
    ingested_at: datetime | None = None
    created_at: datetime


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_id: UUID
    document_id: UUID
    status: str
    attempts: int
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class ReplayResponse(BaseModel):
    job_id: UUID
    status: str


class DocumentListResponse(BaseModel):
    items: list[DocumentOut]
    total: int
