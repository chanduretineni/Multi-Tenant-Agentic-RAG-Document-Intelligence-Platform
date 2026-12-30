"""Shared node plumbing: tracing wrapper, custom stream events, usage accounting."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.config import get_stream_writer

from app.agent.state import AgentState
from app.config import Settings
from app.core.context import get_auth_context
from app.core.errors import Forbidden
from app.observability.timings import get_request_timings
from app.observability.tracing import get_tracer
from app.providers.llm.base import Usage

NodeFn = Callable[[AgentState], Awaitable[dict[str, Any]]]

_SUMMARY_KEYS = ("intent", "route_source", "ticket_ref", "ticket_status", "top_score")


def emit(event: str, **data: Any) -> None:
    """Send a custom stream event (``stream_mode="custom"``); no-op outside a graph run."""
    try:
        writer = get_stream_writer()
    except RuntimeError:
        return
    writer({"event": event, **data})


def record_usage(usage: Usage, settings: Settings) -> None:
    timings = get_request_timings()
    if timings is not None:
        timings.add_usage(usage, settings)


def traced_node(name: str) -> Callable[[NodeFn], NodeFn]:
    def decorator(fn: NodeFn) -> NodeFn:
        async def wrapper(state: AgentState) -> dict[str, Any]:
            if state.get("tenant_id") != get_auth_context().tenant_id:
                raise Forbidden("Thread does not belong to the caller's tenant")
            emit("node_start", node=name)
            started = time.perf_counter()
            with get_tracer().span(name, input={"question": state.get("question")}) as span:
                update = await fn(state)
                summary = {k: update[k] for k in _SUMMARY_KEYS if k in update}
                if "retrieved" in update:
                    summary["n_hits"] = len(update["retrieved"])
                span.update(output=summary)
            emit(
                "node_end",
                node=name,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                summary=summary,
            )
            return update

        wrapper.__name__ = name
        return wrapper

    return decorator
