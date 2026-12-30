"""ingestion jobs and dead letter queue

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-29
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE ingestion_jobs (
          id                   uuid NOT NULL DEFAULT gen_random_uuid(),
          tenant_id            text NOT NULL,
          document_id          uuid NOT NULL,
          status               text NOT NULL DEFAULT 'PENDING',
          attempts             int NOT NULL DEFAULT 0,
          reconcile_count      int NOT NULL DEFAULT 0,
          last_error           text,
          celery_task_id       text,
          request_id           text,
          queued_at            timestamptz,
          started_at           timestamptz,
          heartbeat_at         timestamptz,
          completed_at         timestamptz,
          cache_invalidated_at timestamptz,
          created_at           timestamptz NOT NULL DEFAULT now(),
          updated_at           timestamptz NOT NULL DEFAULT now(),
          CONSTRAINT pk_ingestion_jobs PRIMARY KEY (id),
          CONSTRAINT fk_ingestion_jobs_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES tenants (id),
          CONSTRAINT fk_ingestion_jobs_document_id_documents
            FOREIGN KEY (document_id) REFERENCES documents (id) ON DELETE CASCADE,
          CONSTRAINT uq_ingestion_jobs_document_id UNIQUE (document_id),
          CONSTRAINT ck_ingestion_jobs_status
            CHECK (status IN ('PENDING','QUEUED','PROCESSING','COMPLETED','FAILED','DLQ'))
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_jobs_status_updated ON ingestion_jobs (status, updated_at) "
        "WHERE status IN ('PENDING','QUEUED','PROCESSING','FAILED')"
    )
    op.execute(
        "CREATE INDEX ix_jobs_completed_uninvalidated ON ingestion_jobs (completed_at) "
        "WHERE status = 'COMPLETED' AND cache_invalidated_at IS NULL"
    )

    op.execute(
        """
        CREATE TABLE dead_letter_jobs (
          id            uuid NOT NULL DEFAULT gen_random_uuid(),
          job_id        uuid NOT NULL,
          tenant_id     text NOT NULL,
          document_id   uuid NOT NULL,
          error_class   text NOT NULL,
          error_message text NOT NULL,
          traceback     text,
          attempts      int NOT NULL,
          failed_at     timestamptz NOT NULL DEFAULT now(),
          replayed_at   timestamptz,
          replayed_by   text,
          CONSTRAINT pk_dead_letter_jobs PRIMARY KEY (id),
          CONSTRAINT fk_dead_letter_jobs_job_id_ingestion_jobs
            FOREIGN KEY (job_id) REFERENCES ingestion_jobs (id)
        )
        """
    )
    op.execute("CREATE INDEX ix_dlq_tenant_failed ON dead_letter_jobs (tenant_id, failed_at DESC)")


def downgrade() -> None:
    op.execute("DROP TABLE dead_letter_jobs")
    op.execute("DROP TABLE ingestion_jobs")
