from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.params import Depends as DependsParam
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.streaming import run_graph_sse
from app.api.deps import rate_limit
from app.auth.deps import require_auth
from app.core.context import AuthContext, get_auth_context
from app.core.errors import Conflict, Forbidden, NotFound
from app.db.models import ChatThread, ComplianceTicket
from app.db.session_async import get_async_sessionmaker, get_session
from app.observability.timings import request_timings, start_request_timings

router = APIRouter(prefix="/chat", tags=["chat"])

CHAT_DEPENDENCIES: list[DependsParam] = [Depends(rate_limit("RATE_COST_CHAT"))]


class ChatStreamRequest(BaseModel):
    message: str = Field(min_length=1, max_length=10000)
    thread_id: uuid.UUID | None = None


class ThreadStatusResponse(BaseModel):
    thread_id: uuid.UUID
    status: str
    pending_ticket: dict[str, Any] | None = None


@router.post("/stream", dependencies=CHAT_DEPENDENCIES)
async def chat_stream(
    body: ChatStreamRequest,
    request: Request,
    _ctx: AuthContext = Depends(require_auth),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> StreamingResponse:
    ctx = get_auth_context()
    now = datetime.now(UTC)

    if body.thread_id is None:
        thread_id = uuid.uuid4()
        thread = ChatThread(
            thread_id=thread_id,
            tenant_id=ctx.tenant_id,
            created_by=ctx.sub,
            last_activity_at=now,
        )
        session.add(thread)
        await session.commit()
    else:
        thread_id = body.thread_id
        stmt = select(ChatThread).where(ChatThread.thread_id == thread_id)
        result = await session.execute(stmt)
        existing_thread = result.scalar_one_or_none()
        if existing_thread is None or existing_thread.tenant_id != ctx.tenant_id:
            raise NotFound("Chat thread not found")
        if existing_thread.created_by != ctx.sub:
            raise Forbidden("Thread does not belong to the caller")
        if existing_thread.pending_ticket_id is not None:
            raise Conflict("Thread is awaiting approval")
        existing_thread.last_activity_at = now
        await session.commit()

    t0 = getattr(request.state, "t0", None)
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    graph = request.app.state.graph
    graph_input = {
        "tenant_id": ctx.tenant_id,
        "sub": ctx.sub,
        "thread_id": str(thread_id),
        "request_id": request_id,
        "question": body.message,
    }
    config = {"configurable": {"thread_id": str(thread_id)}}

    async def on_interrupt(approval_data: dict[str, Any]) -> None:
        ticket_id_val = approval_data.get("ticket_id")
        if ticket_id_val:
            tid = uuid.UUID(str(ticket_id_val))
            session_maker = (
                getattr(request.app.state, "session_factory", None) or get_async_sessionmaker()
            )
            async with session_maker() as sess:
                await sess.execute(
                    update(ChatThread)
                    .where(ChatThread.thread_id == thread_id)
                    .values(pending_ticket_id=tid, last_activity_at=datetime.now(UTC))
                )
                await sess.commit()

    async def event_generator() -> AsyncIterator[str]:
        timings, token = start_request_timings(t0=t0)
        try:
            async for chunk in run_graph_sse(
                request=request,
                graph=graph,
                graph_input=graph_input,
                config=config,
                timings=timings,
                thread_id=thread_id,
                request_id=request_id,
                on_interrupt=on_interrupt,
            ):
                yield chunk
        finally:
            request_timings.reset(token)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{thread_id}", response_model=ThreadStatusResponse)
async def get_thread(
    thread_id: uuid.UUID,
    _ctx: AuthContext = Depends(require_auth),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ThreadStatusResponse:
    ctx = get_auth_context()
    stmt = select(ChatThread).where(ChatThread.thread_id == thread_id)
    result = await session.execute(stmt)
    thread = result.scalar_one_or_none()
    if thread is None or thread.tenant_id != ctx.tenant_id:
        raise NotFound("Chat thread not found")

    if thread.pending_ticket_id is not None:
        status = "awaiting_approval"
        t_stmt = select(ComplianceTicket).where(
            ComplianceTicket.id == thread.pending_ticket_id,
            ComplianceTicket.tenant_id == ctx.tenant_id,
        )
        t_result = await session.execute(t_stmt)
        ticket = t_result.scalar_one_or_none()
        pending_ticket = None
        if ticket is not None:
            pending_ticket = {
                "ticket_id": str(ticket.id),
                "ticket_ref": ticket.ticket_ref,
                "status": ticket.status,
                "title": ticket.title,
                "description": ticket.description,
                "severity": ticket.severity,
                "related_doc_slugs": ticket.related_doc_slugs,
                "created_by": ticket.created_by,
                "created_at": ticket.created_at.isoformat() if ticket.created_at else None,
            }
    else:
        status = "idle"
        pending_ticket = None

    return ThreadStatusResponse(
        thread_id=thread.thread_id,
        status=status,
        pending_ticket=pending_ticket,
    )
