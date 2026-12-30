"""chunks and retrieval indexes

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-29
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from app.config import get_settings

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    dim = int(get_settings().EMBEDDING_DIM)  # validated to {384, 768, 1024, 1536}

    op.execute(
        f"""
        CREATE TABLE chunks (
          id               uuid NOT NULL DEFAULT gen_random_uuid(),
          tenant_id        text NOT NULL,
          document_id      uuid NOT NULL,
          allowed_roles    text[] NOT NULL,
          chunk_index      int NOT NULL,
          page_start       int NOT NULL,
          page_end         int NOT NULL,
          section_path     text NOT NULL DEFAULT '',
          content          text NOT NULL,
          token_estimate   int NOT NULL,
          embedding        vector({dim}) NOT NULL,
          embedding_model  text NOT NULL,
          content_tsv      tsvector GENERATED ALWAYS AS (
                             setweight(to_tsvector('simple',  coalesce(section_path,'')), 'A') ||
                             setweight(to_tsvector('english', content), 'B')
                           ) STORED,
          CONSTRAINT pk_chunks PRIMARY KEY (id),
          CONSTRAINT fk_chunks_tenant_id_tenants FOREIGN KEY (tenant_id) REFERENCES tenants (id),
          CONSTRAINT fk_chunks_document_id_documents
            FOREIGN KEY (document_id) REFERENCES documents (id) ON DELETE CASCADE,
          CONSTRAINT uq_chunks_doc_idx UNIQUE (document_id, chunk_index),
          CONSTRAINT ck_chunks_pages CHECK (page_start >= 1 AND page_end >= page_start)
        )
        """
    )
    # Raw SQL: HNSW operator class and WITH options.
    op.execute(
        "CREATE INDEX ix_chunks_embedding_hnsw ON chunks "
        "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
    )
    op.execute("CREATE INDEX ix_chunks_content_tsv ON chunks USING gin (content_tsv)")
    op.execute("CREATE INDEX ix_chunks_tenant ON chunks (tenant_id)")


def downgrade() -> None:
    op.execute("DROP TABLE chunks")
