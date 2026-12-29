"""extensions and core tables

Revision ID: 0001
Revises:
Create Date: 2026-12-29
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.execute(
        """
        CREATE TABLE tenants (
          id          text NOT NULL,
          name        text NOT NULL,
          created_at  timestamptz NOT NULL DEFAULT now(),
          CONSTRAINT pk_tenants PRIMARY KEY (id),
          CONSTRAINT ck_tenants_id_format CHECK (id ~ '^[a-z0-9_]{3,64}$')
        )
        """
    )

    op.execute(
        """
        CREATE TABLE api_keys (
          id          uuid NOT NULL DEFAULT gen_random_uuid(),
          tenant_id   text NOT NULL,
          sub         text NOT NULL,
          roles       text[] NOT NULL,
          key_prefix  text NOT NULL,
          key_hash    bytea NOT NULL,
          expires_at  timestamptz,
          revoked_at  timestamptz,
          created_at  timestamptz NOT NULL DEFAULT now(),
          CONSTRAINT pk_api_keys PRIMARY KEY (id),
          CONSTRAINT fk_api_keys_tenant_id_tenants FOREIGN KEY (tenant_id) REFERENCES tenants (id),
          CONSTRAINT ck_api_keys_roles_nonempty CHECK (cardinality(roles) > 0),
          CONSTRAINT uq_api_keys_prefix UNIQUE (key_prefix)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE documents (
          id              uuid NOT NULL DEFAULT gen_random_uuid(),
          tenant_id       text NOT NULL,
          slug            text NOT NULL,
          title           text NOT NULL,
          filename        text NOT NULL,
          content_type    text NOT NULL,
          size_bytes      bigint NOT NULL,
          sha256          char(64) NOT NULL,
          s3_key          text NOT NULL,
          allowed_roles   text[] NOT NULL,
          uploaded_by     text NOT NULL,
          page_count      int,
          embedding_model text,
          ingested_at     timestamptz,
          created_at      timestamptz NOT NULL DEFAULT now(),
          CONSTRAINT pk_documents PRIMARY KEY (id),
          CONSTRAINT fk_documents_tenant_id_tenants FOREIGN KEY (tenant_id) REFERENCES tenants (id),
          CONSTRAINT ck_documents_content_type
            CHECK (content_type IN ('application/pdf','text/markdown')),
          CONSTRAINT ck_documents_allowed_roles_nonempty CHECK (cardinality(allowed_roles) > 0),
          CONSTRAINT uq_documents_tenant_sha UNIQUE (tenant_id, sha256),
          CONSTRAINT uq_documents_tenant_slug UNIQUE (tenant_id, slug)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE documents")
    op.execute("DROP TABLE api_keys")
    op.execute("DROP TABLE tenants")
    op.execute("DROP EXTENSION IF EXISTS vector")
