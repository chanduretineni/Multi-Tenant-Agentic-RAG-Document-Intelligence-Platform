"""Compliance-ticket tools. Identity and roles come from ``AuthContext``, never from the model."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.schemas import TicketDraft
from app.agent.tools.ticket_repo import TicketRepository
from app.config import Settings
from app.core.context import get_auth_context
from app.core.errors import Forbidden, NotFound, ValidationFailed
from app.db.models import ComplianceTicket


async def propose_ticket(
    session: AsyncSession,
    thread_id: uuid.UUID,
    draft: TicketDraft,
    retrieved_slugs: Collection[str],
) -> ComplianceTicket:
    """Idempotently create a ``pending_approval`` ticket citing only retrieved documents."""
    ctx = get_auth_context()
    unknown = set(draft.related_doc_slugs) - set(retrieved_slugs)
    if unknown:
        raise ValidationFailed(
            "related_doc_slugs must come from retrieved documents: " + ", ".join(sorted(unknown))
        )
    return await TicketRepository(session).propose(thread_id, draft, ctx.sub)


async def finalize_ticket(
    session: AsyncSession,
    ticket_id: uuid.UUID,
    decision: Literal["approve", "reject"],
    reason: str | None,
    settings: Settings,
) -> tuple[ComplianceTicket, bool]:
    """Approver-role and self-approval checks live here; ``reviewed_by`` is the caller's sub."""
    ctx = get_auth_context()
    if not ctx.roles.intersection(settings.APPROVER_ROLES):
        raise Forbidden("Approver role required")

    repo = TicketRepository(session)
    ticket = await repo.get(ticket_id)
    if ticket is None:
        raise NotFound("Ticket not found")
    if not settings.ALLOW_SELF_APPROVAL and ctx.sub == ticket.created_by:
        raise Forbidden("Self-approval is not allowed")
    return await repo.finalize(ticket_id, decision, reason, ctx.sub)
