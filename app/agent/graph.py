"""LangGraph workflow: route -> tools -> (approval gate -> write) | synthesize/validate."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Checkpointer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.nodes.await_approval import make_await_approval
from app.agent.nodes.execute_tools import make_execute_tools
from app.agent.nodes.execute_write import make_execute_write
from app.agent.nodes.route_query import make_route_query
from app.agent.nodes.synthesize_and_validate import make_synthesize_and_validate
from app.agent.state import AgentState
from app.cache.retrieval_cache import RetrievalCache
from app.config import Settings
from app.providers.llm.base import LLMClient
from app.retrieval.service import RetrievalService


@dataclass(frozen=True)
class AgentDeps:
    """Closed over by the nodes; never stored in graph state."""

    llm: LLMClient
    retrieval: RetrievalService
    session_factory: async_sessionmaker[AsyncSession]
    settings: Settings
    cache: RetrievalCache | None = None


def _after_route(state: AgentState) -> str:
    return "synthesize_and_validate" if state["intent"] == "out_of_scope" else "execute_tools"


def _after_tools(state: AgentState) -> str:
    if (
        state["intent"] == "actionable_workflow"
        and state.get("ticket_status") == "pending_approval"
    ):
        return "await_approval"
    return "synthesize_and_validate"


def build_graph(
    checkpointer: Checkpointer, deps: AgentDeps
) -> CompiledStateGraph[AgentState, Any, Any, Any]:
    graph = StateGraph(AgentState)
    nodes: dict[str, Any] = {  # Any: LangGraph's add_node overloads reject our NodeFn alias
        "route_query": make_route_query(deps),
        "execute_tools": make_execute_tools(deps),
        "await_approval": make_await_approval(deps),
        "execute_write": make_execute_write(deps),
        "synthesize_and_validate": make_synthesize_and_validate(deps),
    }
    for name, node in nodes.items():
        graph.add_node(name, node)

    graph.add_edge(START, "route_query")
    graph.add_conditional_edges("route_query", _after_route)
    graph.add_conditional_edges("execute_tools", _after_tools)
    graph.add_edge("await_approval", "execute_write")
    graph.add_edge("execute_write", END)
    graph.add_edge("synthesize_and_validate", END)
    return graph.compile(checkpointer=checkpointer)
