from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.auth.jwt_auth import issue_jwt
from app.config import get_settings
from app.main import create_app
from app.storage.s3 import get_s3_storage

pytestmark = pytest.mark.integration

FIXTURES_DIR = Path("tests/fixtures")


def _get_token(tenant_id: str, sub: str, roles: list[str]) -> str:
    settings = get_settings()
    return issue_jwt(
        tenant_id=tenant_id,
        sub=sub,
        roles=roles,
        ttl_minutes=60,
        settings=settings,
    )


def _seed_tenant(sync_engine: Engine, tenant_id: str, name: str = "Test Tenant") -> None:
    with sync_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name) VALUES (:t, :n) ON CONFLICT (id) DO NOTHING"),
            {"t": tenant_id, "n": name},
        )


@pytest.mark.asyncio
async def test_pdf_upload_happy_path_and_minio_storage(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    _seed_tenant(sync_engine, tenant_id)

    token = _get_token(tenant_id, "alice", ["hr_admin", "legal"])
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    pdf_bytes = (FIXTURES_DIR / "sample_policy.pdf").read_bytes()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
            data={"allowed_roles": "employee,hr_admin", "title": "Sample Policy"},
        )

    assert response.status_code == 202
    data = response.json()
    assert data["duplicate"] is False
    assert data["slug"] == "sample-policy"
    assert data["status"] in ("QUEUED", "PENDING")
    doc_id = data["document_id"]

    # Verify rows in DB
    with sync_engine.connect() as conn:
        doc = (
            conn.execute(
                text("SELECT tenant_id, slug, title, sha256, s3_key FROM documents WHERE id = :id"),
                {"id": doc_id},
            )
            .mappings()
            .first()
        )
        assert doc is not None
        assert doc["tenant_id"] == tenant_id
        assert doc["slug"] == "sample-policy"

        job = (
            conn.execute(
                text("SELECT status FROM ingestion_jobs WHERE document_id = :id"),
                {"id": doc_id},
            )
            .mappings()
            .first()
        )
        assert job is not None

    # Verify bytes stored in MinIO
    storage = get_s3_storage()
    stored_bytes = storage.get_bytes(doc["s3_key"])
    assert stored_bytes == pdf_bytes


@pytest.mark.asyncio
async def test_duplicate_upload_is_idempotent_no_second_job(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    _seed_tenant(sync_engine, tenant_id)

    token = _get_token(tenant_id, "alice", ["hr_admin"])
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    pdf_bytes = (FIXTURES_DIR / "sample_policy.pdf").read_bytes()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        # First upload -> 202
        res1 = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
            data={"allowed_roles": "hr_admin"},
        )
        assert res1.status_code == 202
        d1 = res1.json()
        assert d1["duplicate"] is False

        # Second upload -> 200 duplicate: true
        res2 = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
            data={"allowed_roles": "hr_admin"},
        )
        assert res2.status_code == 200
        d2 = res2.json()
        assert d2["duplicate"] is True
        assert d2["document_id"] == d1["document_id"]
        assert d2["job_id"] == d1["job_id"]
        assert d2["slug"] == d1["slug"]

    # Verify exactly one document and one job exist
    with sync_engine.connect() as conn:
        doc_count = conn.execute(
            text("SELECT count(*) FROM documents WHERE tenant_id = :t"),
            {"t": tenant_id},
        ).scalar()
        job_count = conn.execute(
            text("SELECT count(*) FROM ingestion_jobs WHERE tenant_id = :t"),
            {"t": tenant_id},
        ).scalar()
        assert doc_count == 1
        assert job_count == 1


@pytest.mark.asyncio
async def test_concurrent_duplicate_uploads_race(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    _seed_tenant(sync_engine, tenant_id)

    token = _get_token(tenant_id, "alice", ["legal"])
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    pdf_bytes = (FIXTURES_DIR / "sample_policy.pdf").read_bytes()

    async def _do_upload() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
            base_url="http://test",
        ) as client:
            return await client.post(
                "/api/v1/documents",
                headers={"Authorization": f"Bearer {token}"},
                files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
                data={"allowed_roles": "legal"},
            )

    responses = await asyncio.gather(*[_do_upload() for _ in range(10)])

    status_codes = [r.status_code for r in responses]
    assert 202 in status_codes
    assert all(code in (200, 202) for code in status_codes)

    doc_ids = {r.json()["document_id"] for r in responses}
    assert len(doc_ids) == 1

    with sync_engine.connect() as conn:
        doc_count = conn.execute(
            text("SELECT count(*) FROM documents WHERE tenant_id = :t"),
            {"t": tenant_id},
        ).scalar()
        job_count = conn.execute(
            text("SELECT count(*) FROM ingestion_jobs WHERE tenant_id = :t"),
            {"t": tenant_id},
        ).scalar()
        assert doc_count == 1
        assert job_count == 1


@pytest.mark.asyncio
async def test_same_file_different_tenants(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_a = f"tenant_a_{uuid.uuid4().hex[:6]}"
    tenant_b = f"tenant_b_{uuid.uuid4().hex[:6]}"
    _seed_tenant(sync_engine, tenant_a)
    _seed_tenant(sync_engine, tenant_b)

    token_a = _get_token(tenant_a, "alice", ["hr_admin"])
    token_b = _get_token(tenant_b, "bob", ["hr_admin"])
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    pdf_bytes = (FIXTURES_DIR / "sample_policy.pdf").read_bytes()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        res_a = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token_a}"},
            files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
            data={"allowed_roles": "hr_admin"},
        )
        res_b = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token_b}"},
            files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
            data={"allowed_roles": "hr_admin"},
        )

    assert res_a.status_code == 202
    assert res_b.status_code == 202
    assert res_a.json()["document_id"] != res_b.json()["document_id"]


@pytest.mark.asyncio
async def test_upload_oversize_file(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    _seed_tenant(sync_engine, tenant_id)

    token = _get_token(tenant_id, "alice", ["hr_admin"])
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    settings = get_settings()
    # Create bytes exceeding MAX_UPLOAD_MB
    oversize_bytes = b"%PDF-" + b"x" * (settings.MAX_UPLOAD_MB * 1024 * 1024 + 1024)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        res = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("large.pdf", oversize_bytes, "application/pdf")},
            data={"allowed_roles": "hr_admin"},
        )

    assert res.status_code == 413
    assert res.json()["error"]["code"] == "payload_too_large"


@pytest.mark.asyncio
async def test_upload_unauthorized_role(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    _seed_tenant(sync_engine, tenant_id)

    # employee is not in UPLOAD_ROLES (hr_admin, legal)
    token = _get_token(tenant_id, "eve", ["employee"])
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    pdf_bytes = (FIXTURES_DIR / "sample_policy.pdf").read_bytes()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        res = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
            data={"allowed_roles": "employee"},
        )

    assert res.status_code == 403
    assert res.json()["error"]["code"] == "forbidden"


@pytest.mark.asyncio
async def test_upload_invalid_file_type(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    _seed_tenant(sync_engine, tenant_id)

    token = _get_token(tenant_id, "alice", ["hr_admin"])
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    # Fake PDF bytes without %PDF- header
    bad_bytes = b"NOT A REAL PDF FILE CONTENT AT ALL"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        res = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("fake.pdf", bad_bytes, "application/pdf")},
            data={"allowed_roles": "hr_admin"},
        )

    assert res.status_code == 415
    assert res.json()["error"]["code"] == "unsupported_media_type"


@pytest.mark.asyncio
async def test_upload_broker_down_leaves_job_pending(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    _seed_tenant(sync_engine, tenant_id)

    token = _get_token(tenant_id, "alice", ["hr_admin"])
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    pdf_bytes = (FIXTURES_DIR / "sample_policy.pdf").read_bytes()

    with patch(
        "app.worker.celery_app.celery_app.send_task", side_effect=RuntimeError("Redis down")
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
            base_url="http://test",
        ) as client:
            res = await client.post(
                "/api/v1/documents",
                headers={"Authorization": f"Bearer {token}"},
                files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
                data={"allowed_roles": "hr_admin"},
            )

    assert res.status_code == 202
    data = res.json()
    assert data["status"] == "PENDING"

    # In DB, job remains PENDING for reconciler
    with sync_engine.connect() as conn:
        status = conn.execute(
            text("SELECT status FROM ingestion_jobs WHERE id = :id"),
            {"id": data["job_id"]},
        ).scalar()
        assert status == "PENDING"


@pytest.mark.asyncio
async def test_list_and_get_documents_acl(
    async_engine: AsyncEngine,
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    _seed_tenant(sync_engine, tenant_id)

    token_admin = _get_token(tenant_id, "alice", ["hr_admin"])
    token_emp = _get_token(tenant_id, "bob", ["employee"])
    token_legal = _get_token(tenant_id, "carol", ["legal"])

    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    pdf_bytes = (FIXTURES_DIR / "sample_policy.pdf").read_bytes()
    md_bytes = (FIXTURES_DIR / "sample_policy.md").read_bytes()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        # Doc 1: visible to employee and hr_admin
        res1 = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token_admin}"},
            files={"file": ("sample_policy.pdf", pdf_bytes, "application/pdf")},
            data={"allowed_roles": "employee,hr_admin", "title": "Employee Handbook"},
        )
        doc1_id = res1.json()["document_id"]

        # Doc 2: visible ONLY to legal
        res2 = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token_admin}"},
            files={"file": ("sample_policy.md", md_bytes, "text/markdown")},
            data={"allowed_roles": "legal", "title": "Legal Secrets"},
        )
        doc2_id = res2.json()["document_id"]

        # Employee listing: sees Doc 1, NOT Doc 2
        emp_list = await client.get(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token_emp}"},
        )
        assert emp_list.status_code == 200
        emp_doc_ids = [d["id"] for d in emp_list.json()]
        assert doc1_id in emp_doc_ids
        assert doc2_id not in emp_doc_ids

        # Legal listing: sees Doc 2, NOT Doc 1
        legal_list = await client.get(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {token_legal}"},
        )
        assert legal_list.status_code == 200
        legal_doc_ids = [d["id"] for d in legal_list.json()]
        assert doc2_id in legal_doc_ids
        assert doc1_id not in legal_doc_ids

        # Direct GET: employee can get Doc 1, but gets 404 for Doc 2
        get_doc1 = await client.get(
            f"/api/v1/documents/{doc1_id}",
            headers={"Authorization": f"Bearer {token_emp}"},
        )
        assert get_doc1.status_code == 200
        assert get_doc1.json()["title"] == "Employee Handbook"

        get_doc2 = await client.get(
            f"/api/v1/documents/{doc2_id}",
            headers={"Authorization": f"Bearer {token_emp}"},
        )
        assert get_doc2.status_code == 404
        assert get_doc2.json()["error"]["code"] == "not_found"
