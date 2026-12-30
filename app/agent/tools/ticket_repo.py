"""Compliance-ticket persistence. Async only; tenant always comes from ``get_auth_context()``."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.schemas import TicketDraft
from app.core.context import get_auth_context
from app.core.errors import NotFound
from app.db.models import ComplianceTicket

TOOL_NAME = "create_compliance_ticket"


def canonical_json(draft: TicketDraft) -> str:
    return json.dumps(
        draft.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def build_idempotency_key(tenant_id: str, thread_id: uuid.UUID, draft: TicketDraft) -> str:
    raw = f"{tenant_id}|{thread_id}|{TOOL_NAME}|{canonical_json(draft)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class TicketRepository:
    """Every method is tenant-scoped via the ambient ``AuthContext`` (no tenant parameter).

    ``propose`` and ``finalize`` commit the session's transaction before returning, so the
    ``FOR UPDATE`` row lock taken by ``finalize`` is released as soon as the decision is stored.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def propose(
        self, thread_id: uuid.UUID, draft: TicketDraft, created_by: str
    ) -> ComplianceTicket:
        tenant_id = get_auth_context().tenant_id
        key = build_idempotency_key(tenant_id, thread_id, draft)
        stmt = (
            pg_insert(ComplianceTicket)
            .values(
                tenant_id=tenant_id,
                ticket_ref="TKT-" + uuid.uuid4().hex[:8],
                thread_id=thread_id,
                idempotency_key=key,
                title=draft.title,
                description=draft.description,
                severity=draft.severity,
                related_doc_slugs=draft.related_doc_slugs,
                created_by=created_by,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
        )
        await self._session.execute(stmt)
        ticket = (
            await self._session.execute(
                select(ComplianceTicket)
                .where(
                    ComplianceTicket.tenant_id == tenant_id,
                    ComplianceTicket.idempotency_key == key,
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        await self._session.commit()
        return ticket

    async def get(self, ticket_id: uuid.UUID) -> ComplianceTicket | None:
        tenant_id = get_auth_context().tenant_id
        return (
            await self._session.execute(
                select(ComplianceTicket)
                .where(
                    ComplianceTicket.id == ticket_id,
                    ComplianceTicket.tenant_id == tenant_id,
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def get_for_thread(self, thread_id: uuid.UUID) -> ComplianceTicket | None:
        """Most recent ticket of the thread within the caller's tenant."""
        tenant_id = get_auth_context().tenant_id
        return (
            await self._session.execute(
                select(ComplianceTicket)
                .where(
                    ComplianceTicket.thread_id == thread_id,
                    ComplianceTicket.tenant_id == tenant_id,
                )
                .order_by(ComplianceTicket.created_at.desc(), ComplianceTicket.id)
                .limit(1)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def finalize(
        self,
        ticket_id: uuid.UUID,
        decision: Literal["approve", "reject"],
        reason: str | None,
        reviewed_by: str,
    ) -> tuple[ComplianceTicket, bool]:
        """Move ``pending_approval`` to approved/rejected. Returns ``(ticket, changed)``."""
        tenant_id = get_auth_context().tenant_id
        ticket = (
            await self._session.execute(
                select(ComplianceTicket)
                .where(
                    ComplianceTicket.id == ticket_id,
                    ComplianceTicket.tenant_id == tenant_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if ticket is None:
            await self._session.rollback()
            raise NotFound("Ticket not found")
        if ticket.status != "pending_approval":
            await self._session.commit()
            return ticket, False
        await self._session.execute(
            update(ComplianceTicket)
            .where(ComplianceTicket.id == ticket_id, ComplianceTicket.tenant_id == tenant_id)
            .values(
                status="approved" if decision == "approve" else "rejected",
                reviewed_by=reviewed_by,
                reviewed_at=func.now(),
                decision_reason=reason,
            )
            .execution_options(synchronize_session=False)
        )
        await self._session.refresh(ticket)
        await self._session.commit()
        return ticket, True
