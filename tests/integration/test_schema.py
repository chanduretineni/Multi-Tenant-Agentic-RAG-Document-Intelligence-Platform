from __future__ import annotations

import hashlib
import uuid

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Chunk, Document, Tenant

pytestmark = pytest.mark.integration

SHA_A = hashlib.sha256(b"a").hexdigest()
SHA_B = hashlib.sha256(b"b").hexdigest()


def _insert_tenant(conn, tenant_id: str = "acme_corp") -> None:  # type: ignore[no-untyped-def]
    conn.execute(
        text("INSERT INTO tenants (id, name) VALUES (:i, :n) ON CONFLICT DO NOTHING"),
        {"i": tenant_id, "n": tenant_id},
    )


def _insert_document(
    conn,  # type: ignore[no-untyped-def]
    *,
    tenant_id: str = "acme_corp",
    slug: str = "doc-one",
    sha256: str = SHA_A,
) -> uuid.UUID:
    _insert_tenant(conn, tenant_id)
    return conn.execute(
        text(
            "INSERT INTO documents (tenant_id, slug, title, filename, content_type, size_bytes, "
            "sha256, s3_key, allowed_roles, uploaded_by) VALUES "
            "(:t, :slug, 'T', 'f.pdf', 'application/pdf', 1, :sha, 'k', ARRAY['employee'], "
            "'alice') "
            "RETURNING id"
        ),
        {"t": tenant_id, "slug": slug, "sha": sha256},
    ).scalar_one()


def test_unique_tenant_sha_rejects_duplicate(sync_engine: Engine) -> None:
    with sync_engine.begin() as conn:
        _insert_document(conn, slug="one", sha256=SHA_A)
        # same sha in another tenant is allowed
        _insert_document(conn, tenant_id="globex", slug="one", sha256=SHA_A)
    with pytest.raises(IntegrityError, match="uq_documents_tenant_sha"):
        with sync_engine.begin() as conn:
            _insert_document(conn, slug="two", sha256=SHA_A)


def test_unique_tenant_slug_rejects_duplicate(sync_engine: Engine) -> None:
    with sync_engine.begin() as conn:
        _insert_document(conn, slug="same", sha256=SHA_A)
    with pytest.raises(IntegrityError, match="uq_documents_tenant_slug"):
        with sync_engine.begin() as conn:
            _insert_document(conn, slug="same", sha256=SHA_B)


def test_embedding_column_dimension_matches_settings(sync_engine: Engine) -> None:
    with sync_engine.connect() as conn:
        typmod = conn.execute(
            text(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
            )
        ).scalar_one()
    assert typmod == get_settings().EMBEDDING_DIM


def test_hnsw_gin_and_tenant_indexes_exist(sync_engine: Engine) -> None:
    with sync_engine.connect() as conn:
        defs = dict(
            conn.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'chunks'")
            ).all()
        )
    hnsw = defs["ix_chunks_embedding_hnsw"]
    assert "USING hnsw" in hnsw and "vector_cosine_ops" in hnsw
    assert "m='16'" in hnsw and "ef_construction='64'" in hnsw
    assert "USING gin (content_tsv)" in defs["ix_chunks_content_tsv"]
    assert "(tenant_id)" in defs["ix_chunks_tenant"]


def test_chunk_pages_check_rejects_inverted_range(sync_engine: Engine) -> None:
    dim = get_settings().EMBEDDING_DIM
    vec = "[" + ",".join(["0"] * dim) + "]"
    with sync_engine.begin() as conn:
        doc_id = _insert_document(conn)
    with pytest.raises(IntegrityError, match="ck_chunks_pages"):
        with sync_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO chunks (tenant_id, document_id, allowed_roles, chunk_index, "
                    "page_start, page_end, content, token_estimate, embedding, embedding_model) "
                    "VALUES ('acme_corp', :d, ARRAY['employee'], 0, 3, 2, 'x', 1, "
                    "CAST(:v AS vector), 'm')"
                ),
                {"d": doc_id, "v": vec},
            )


def test_job_status_check_rejects_unknown_value(sync_engine: Engine) -> None:
    with sync_engine.begin() as conn:
        doc_id = _insert_document(conn)
    with pytest.raises(IntegrityError, match="ck_ingestion_jobs_status"):
        with sync_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ingestion_jobs (tenant_id, document_id, status) "
                    "VALUES ('acme_corp', :d, 'BOGUS')"
                ),
                {"d": doc_id},
            )


def test_orm_roundtrip_sync_with_vector_and_generated_tsv(sync_engine: Engine) -> None:
    dim = get_settings().EMBEDDING_DIM
    with Session(sync_engine, expire_on_commit=False) as session:
        session.add(Tenant(id="acme_corp", name="Acme"))
        session.flush()  # models declare no relationships, so order FK parents explicitly
        doc = Document(
            tenant_id="acme_corp",
            slug="orm-doc",
            title="T",
            filename="f.md",
            content_type="text/markdown",
            size_bytes=1,
            sha256=SHA_A,
            s3_key="k",
            allowed_roles=["employee"],
            uploaded_by="alice",
        )
        session.add(doc)
        session.flush()
        session.add(
            Chunk(
                tenant_id="acme_corp",
                document_id=doc.id,
                allowed_roles=["employee"],
                chunk_index=0,
                page_start=1,
                page_end=1,
                section_path="4. Access",
                content="Passwords rotate every 90 days",
                token_estimate=6,
                embedding=[0.5] * dim,
                embedding_model="m",
            )
        )
        session.commit()

        chunk = session.execute(select(Chunk)).scalar_one()
        assert len(chunk.embedding) == dim
        assert "password" in chunk.content_tsv  # generated column, english stemming


async def test_async_engine_reads_orm_rows(sync_engine: Engine, async_engine: AsyncEngine) -> None:
    with sync_engine.begin() as conn:
        _insert_document(conn, slug="async-doc")
    async with AsyncSession(async_engine, expire_on_commit=False) as session:
        doc = (await session.execute(select(Document))).scalar_one()
    assert doc.slug == "async-doc"
