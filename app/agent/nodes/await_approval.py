"""Human-in-the-loop gate. LangGraph re-runs an interrupted node from its first line on resume,
so this node must have no side effects before ``interrupt()``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from langgraph.types import interrupt

from app.agent.nodes._common import NodeFn, traced_node
from app.agent.state import AgentState

if TYPE_CHECKING:
    from app.agent.graph import AgentDeps


def make_await_approval(deps: AgentDeps) -> NodeFn:
    @traced_node("await_approval")
    async def await_approval(state: AgentState) -> dict[str, Any]:
        approval = interrupt(
            {
                "type": "approval_required",
                "ticket_id": state["ticket_id"],
                "ticket_ref": state["ticket_ref"],
                "action": "create_compliance_ticket",
                "args": state["ticket_draft"],
            }
        )
        return {"approval": approval}

    return await_approval
