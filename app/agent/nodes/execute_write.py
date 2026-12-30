"""The only write. No LLM calls; reviewer identity comes from ``AuthContext`` in the tool."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from app.agent.nodes._common import NodeFn, traced_node
from app.agent.nodes.answers import plain_answer
from app.agent.state import AgentState
from app.agent.tools.ticket_tool import finalize_ticket
from app.core.errors import ValidationFailed

if TYPE_CHECKING:
    from app.agent.graph import AgentDeps


def make_execute_write(deps: AgentDeps) -> NodeFn:
    @traced_node("execute_write")
    async def execute_write(state: AgentState) -> dict[str, Any]:
        approval = state["approval"]
        decision = approval.get("decision")
        if decision not in ("approve", "reject"):
            raise ValidationFailed("decision must be 'approve' or 'reject'")
        async with deps.session_factory() as session:
            ticket, _ = await finalize_ticket(
                session,
                uuid.UUID(state["ticket_id"]),
                decision,
                approval.get("reason"),
                deps.settings,
            )
        # Built from the stored row so a concurrent/earlier finisher is reported faithfully.
        if ticket.status == "approved":
            message = f"Ticket {ticket.ticket_ref} created."
        elif ticket.decision_reason:
            message = f"Ticket {ticket.ticket_ref} rejected: {ticket.decision_reason}"
        else:
            message = f"Ticket {ticket.ticket_ref} rejected."
        return {
            "ticket_status": ticket.status,
            "answer": plain_answer(message),
            "answer_changed": False,
        }

    return execute_write
