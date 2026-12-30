"""Server-Sent Events formatting and LangGraph execution stream runner."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog
from starlette.requests import Request

if TYPE_CHECKING:
    from app.observability.timings import RequestTimings

logger = structlog.get_logger(__name__)


def sse_format(event: str, data: dict[str, Any], seq: int) -> str:
    """Format an SSE message with monotonic seq and ISO 8601 timestamp in JSON data."""
    payload = {
        "seq": seq,
        "ts": datetime.now(UTC).isoformat(),
        **data,
    }
    return f"event: {event}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


async def run_graph_sse(
    request: Request,
    graph: Any,
    graph_input: dict[str, Any],
    config: dict[str, Any],
    timings: RequestTimings,
    thread_id: str | uuid.UUID,
    request_id: str,
    on_interrupt: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> AsyncIterator[str]:
    """Execute the compiled LangGraph workflow and yield SSE event chunks."""
    seq = 1
    thread_id_str = str(thread_id)
    yield sse_format("thread", {"thread_id": thread_id_str, "request_id": request_id}, seq)

    interrupted = False
    next_task: asyncio.Task[Any] | None = None
    first_token_seen = False

    try:
        aiter = graph.astream(graph_input, config, stream_mode=["custom", "updates"]).__aiter__()

        while True:
            if await request.is_disconnected():
                break

            if next_task is None:
                next_task = asyncio.create_task(aiter.__anext__())

            done, _ = await asyncio.wait([next_task], timeout=15.0)
            if not done:
                if await request.is_disconnected():
                    break
                yield ": ping\n\n"
                continue

            try:
                mode, chunk = next_task.result()
            except StopAsyncIteration:
                next_task = None
                break
            finally:
                next_task = None

            if mode == "custom":
                if isinstance(chunk, dict) and "event" in chunk:
                    event_name = chunk["event"]
                    event_data = {k: v for k, v in chunk.items() if k != "event"}
                    if event_name == "token" and not first_token_seen:
                        first_token_seen = True
                        timings.mark_first_token()
                    seq += 1
                    yield sse_format(event_name, event_data, seq)

            elif mode == "updates":
                if isinstance(chunk, dict) and "__interrupt__" in chunk:
                    interrupted = True
                    interrupts = chunk["__interrupt__"]
                    first_intr = interrupts[0]
                    val = first_intr.value if hasattr(first_intr, "value") else first_intr
                    if not isinstance(val, dict):
                        val = {}
                    approval_data = {
                        "ticket_id": val.get("ticket_id"),
                        "ticket_ref": val.get("ticket_ref"),
                        "action": val.get("action", "create_compliance_ticket"),
                        "args": val.get("args", {}),
                        "approve_url": f"/api/v1/chat/{thread_id_str}/approve",
                    }
                    if on_interrupt is not None:
                        await on_interrupt(approval_data)
                    seq += 1
                    yield sse_format("approval_required", approval_data, seq)

        # Fallback check for interrupts via aget_state if not caught during streaming
        if not interrupted and not await request.is_disconnected():
            state = await graph.aget_state(config)
            tasks = getattr(state, "tasks", [])
            for task in tasks:
                task_interrupts = getattr(task, "interrupts", ())
                if task_interrupts:
                    interrupted = True
                    intr = task_interrupts[0]
                    val = intr.value if hasattr(intr, "value") else intr
                    if not isinstance(val, dict):
                        val = {}
                    approval_data = {
                        "ticket_id": val.get("ticket_id"),
                        "ticket_ref": val.get("ticket_ref"),
                        "action": val.get("action", "create_compliance_ticket"),
                        "args": val.get("args", {}),
                        "approve_url": f"/api/v1/chat/{thread_id_str}/approve",
                    }
                    if on_interrupt is not None:
                        await on_interrupt(approval_data)
                    seq += 1
                    yield sse_format("approval_required", approval_data, seq)
                    break

        if not interrupted and not await request.is_disconnected():
            state = await graph.aget_state(config)
            timings.finish()
            values = getattr(state, "values", {})
            ans = values.get("answer", {}) if isinstance(values, dict) else {}
            if not isinstance(ans, dict):
                ans = {}
            final_data = {
                "answer": ans.get("answer"),
                "citations": ans.get("citations", []),
                "refused": ans.get("refused", False),
                "refusal_reason": ans.get("refusal_reason"),
                "intent": (
                    values.get("intent", "document_qa")
                    if isinstance(values, dict)
                    else "document_qa"
                ),
                "answer_changed": (
                    values.get("answer_changed", False) if isinstance(values, dict) else False
                ),
                "metrics": timings.metrics(),
            }
            timings.intent = final_data["intent"]
            timings.refused = bool(final_data["refused"])
            timings.citation_valid = final_data["refusal_reason"] != "citation_validation_failed"
            seq += 1
            yield sse_format("final", final_data, seq)

    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("run_graph_sse_error", error=str(exc))
        if not await request.is_disconnected():
            code = getattr(exc, "code", "internal_error")
            message = getattr(exc, "message", str(exc))
            seq += 1
            yield sse_format("error", {"code": code, "message": message}, seq)
    finally:
        if next_task is not None and not next_task.done():
            next_task.cancel()
            with suppress(asyncio.CancelledError, StopAsyncIteration, Exception):
                await next_task
        if not await request.is_disconnected():
            seq += 1
            yield sse_format("done", {}, seq)
