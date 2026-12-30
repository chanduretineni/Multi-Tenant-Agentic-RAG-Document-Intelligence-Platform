"""chat threads and compliance tickets

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-30
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE chat_threads (
          thread_id         uuid NOT NULL,
          tenant_id         text NOT NULL,
          created_by        text NOT NULL,
          pending_ticket_id uuid,
          created_at        timestamptz NOT NULL DEFAULT now(),
          last_activity_at  timestamptz NOT NULL DEFAULT now(),
          CONSTRAINT pk_chat_threads PRIMARY KEY (thread_id),
          CONSTRAINT fk_chat_threads_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES tenants (id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE compliance_tickets (
          id                uuid NOT NULL DEFAULT gen_random_uuid(),
          tenant_id         text NOT NULL,
          ticket_ref        text NOT NULL,
          thread_id         uuid NOT NULL,
          idempotency_key   text NOT NULL,
          title             text NOT NULL,
          description       text NOT NULL,
          severity          text NOT NULL,
          related_doc_slugs text[] NOT NULL DEFAULT '{}',
          status            text NOT NULL DEFAULT 'pending_approval',
          created_by        text NOT NULL,
          created_at        timestamptz NOT NULL DEFAULT now(),
          reviewed_by       text,
          reviewed_at       timestamptz,
          decision_reason   text,
          CONSTRAINT pk_compliance_tickets PRIMARY KEY (id),
          CONSTRAINT fk_compliance_tickets_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES tenants (id),
          CONSTRAINT fk_compliance_tickets_thread_id_chat_threads
            FOREIGN KEY (thread_id) REFERENCES chat_threads (thread_id),
          CONSTRAINT uq_ticket_idem UNIQUE (tenant_id, idempotency_key),
          CONSTRAINT uq_ticket_ref UNIQUE (tenant_id, ticket_ref),
          CONSTRAINT ck_compliance_tickets_severity
            CHECK (severity IN ('low','medium','high','critical')),
          CONSTRAINT ck_compliance_tickets_status
            CHECK (status IN ('pending_approval','approved','rejected')),
          CONSTRAINT ck_ticket_review_audit CHECK (
            (status = 'pending_approval' AND reviewed_by IS NULL AND reviewed_at IS NULL)
            OR (status <> 'pending_approval' AND reviewed_by IS NOT NULL
                AND reviewed_at IS NOT NULL)
          )
        )
        """
    )
    op.execute("CREATE INDEX ix_tickets_tenant_status ON compliance_tickets (tenant_id, status)")


def downgrade() -> None:
    op.execute("DROP TABLE compliance_tickets")
    op.execute("DROP TABLE chat_threads")
