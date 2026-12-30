from __future__ import annotations

import uuid

import pytest
from sqlalchemy import Engine, text

from app.config import get_settings

pytestmark = pytest.mark.integration


def _seed(conn_engine: Engine) -> None:
    dim = get_settings().EMBEDDING_DIM
    zero_vec = "[" + ",".join(["0"] * dim) + "]"
    doc_id = uuid.uuid4()
    with conn_engine.begin() as conn:
        conn.execute(text("INSERT INTO tenants (id, name) VALUES ('acme_corp', 'Acme')"))
        conn.execute(
            text(
                "INSERT INTO documents (id, tenant_id, slug, title, filename, content_type, "
                "size_bytes, sha256, s3_key, allowed_roles, uploaded_by) VALUES "
                "(:id, 'acme_corp', 'pol', 'Pol', 'pol.pdf', 'application/pdf', 1, :sha, "
                "'k', ARRAY['employee'], 'alice')"
            ),
            {"id": doc_id, "sha": "a" * 64},
        )
        for idx, content in enumerate(
            [
                "POL-SEC-014: passwords must be rotated every 90 days.",
                "POL-SEC-019: incidents must be reported within 24 hours.",
            ]
        ):
            conn.execute(
                text(
                    "INSERT INTO chunks (tenant_id, document_id, allowed_roles, chunk_index, "
                    "page_start, page_end, section_path, content, token_estimate, embedding, "
                    "embedding_model) VALUES ('acme_corp', :d, ARRAY['employee'], :i, 1, 1, "
                    "'Policy', :c, 10, CAST(:v AS vector), 'mock')"
                ),
                {"d": doc_id, "i": idx, "c": content, "v": zero_vec},
            )


def _matches(engine: Engine, query: str) -> list[str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT content FROM chunks "
                "WHERE content_tsv @@ to_tsquery('english', :q) ORDER BY chunk_index"
            ),
            {"q": query},
        ).scalars()
        return list(rows)


def test_policy_id_query_matches_only_its_own_chunk(sync_engine: Engine) -> None:
    _seed(sync_engine)

    hits_014 = _matches(sync_engine, "POL-SEC-014")
    assert len(hits_014) == 1
    assert hits_014[0].startswith("POL-SEC-014")

    hits_019 = _matches(sync_engine, "POL-SEC-019")
    assert len(hits_019) == 1
    assert hits_019[0].startswith("POL-SEC-019")
