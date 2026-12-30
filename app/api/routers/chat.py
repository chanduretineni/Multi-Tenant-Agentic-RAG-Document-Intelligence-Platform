from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.params import Depends as DependsParam
from fastapi.responses import StreamingResponse
from langgraph.types import Command
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.streaming import run_graph_sse
from app.agent.tools.ticket_repo import TicketRepository
from app.api.deps import rate_limit
from app.auth.deps import require_auth
from app.config import get_settings
from app.core.context import AuthContext, get_auth_context
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.db.models import ChatThread, ComplianceTicket
from app.db.session_async import get_async_sessionmaker, get_session
from app.observability.request_scope import observed_request

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])

CHAT_DEPENDENCIES: list[DependsParam] = [Depends(rate_limit("RATE_COST_CHAT"))]
APPROVE_DEPENDENCIES: list[DependsParam] = [Depends(rate_limit("RATE_COST_SEARCH"))]

APPROVE_LOCK_TTL_S = 30
_DECISION_STATUS = {"approve": "approved", "reject": "rejected"}
_RELEASE_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) "
    "else return 0 end"
)


class ChatStreamRequest(BaseModel):
    message: str = Field(min_length=1, max_length=10000)
    thread_id: uuid.UUID | None = None


class ThreadStatusResponse(BaseModel):
    thread_id: uuid.UUID
    status: str
    pending_ticket: dict[str, Any] | None = None


class ApproveRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=500)


class ApproveResponse(BaseModel):
    thread_id: uuid.UUID
    ticket: dict[str, Any]
    message: str
    idempotent_replay: bool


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
        with observed_request(
            name="chat.stream",
            request_id=request_id,
            tenant_id=ctx.tenant_id,
            user_id=ctx.sub,
            thread_id=str(thread_id),
            mode=get_settings().AGENT_RETRIEVAL_MODE,
            t0=t0,
        ) as timings:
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


def _ticket_json(ticket: ComplianceTicket) -> dict[str, Any]:
    return {
        "ticket_id": str(ticket.id),
        "ticket_ref": ticket.ticket_ref,
        "status": ticket.status,
        "created_by": ticket.created_by,
        "reviewed_by": ticket.reviewed_by,
        "decision_reason": ticket.decision_reason,
        "reviewed_at": ticket.reviewed_at.isoformat() if ticket.reviewed_at else None,
    }


def _ticket_message(ticket: ComplianceTicket) -> str:
    if ticket.status == "approved":
        return f"Ticket {ticket.ticket_ref} created."
    if ticket.decision_reason:
        return f"Ticket {ticket.ticket_ref} rejected: {ticket.decision_reason}"
    return f"Ticket {ticket.ticket_ref} rejected."


def _approve_response(
    thread_id: uuid.UUID, ticket: ComplianceTicket, *, replay: bool
) -> ApproveResponse:
    return ApproveResponse(
        thread_id=thread_id,
        ticket=_ticket_json(ticket),
        message=_ticket_message(ticket),
        idempotent_replay=replay,
    )


def _replay_or_conflict(
    thread_id: uuid.UUID, ticket: ComplianceTicket, decision: Literal["approve", "reject"]
) -> ApproveResponse:
    """Rule 3: the ticket is already decided; same decision replays, a different one conflicts."""
    if ticket.status != _DECISION_STATUS[decision]:
        raise Conflict("Ticket has already been decided differently")
    return _approve_response(thread_id, ticket, replay=True)


async def _reload_ticket(repo: TicketRepository, ticket_id: uuid.UUID) -> ComplianceTicket:
    ticket = await repo.get(ticket_id)
    if ticket is None:
        raise NotFound("Ticket not found")
    return ticket


@router.post(
    "/{thread_id}/approve", response_model=ApproveResponse, dependencies=APPROVE_DEPENDENCIES
)
async def approve_thread(
    thread_id: uuid.UUID,
    body: ApproveRequest,
    request: Request,
    _ctx: AuthContext = Depends(require_auth),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ApproveResponse:
    ctx = get_auth_context()
    with observed_request(
        name="chat.approve",
        request_id=getattr(request.state, "request_id", None),
        tenant_id=ctx.tenant_id,
        user_id=ctx.sub,
        thread_id=str(thread_id),
        mode=get_settings().AGENT_RETRIEVAL_MODE,
        t0=getattr(request.state, "t0", None),
    ):
        return await _approve(thread_id, body, request, session)


async def _approve(
    thread_id: uuid.UUID, body: ApproveRequest, request: Request, session: AsyncSession
) -> ApproveResponse:
    ctx = get_auth_context()
    settings = get_settings()
    graph = request.app.state.graph
    config = {"configurable": {"thread_id": str(thread_id)}}

    # Rule 1: thread ownership (table + checkpoint state), then a ticket must exist.
    thread = (
        await session.execute(select(ChatThread).where(ChatThread.thread_id == thread_id))
    ).scalar_one_or_none()
    if thread is None or thread.tenant_id != ctx.tenant_id:
        raise NotFound("Chat thread not found")
    state = await graph.aget_state(config)
    if state.values and state.values.get("tenant_id") != ctx.tenant_id:
        raise NotFound("Chat thread not found")
    repo = TicketRepository(session)
    ticket = await repo.get_for_thread(thread_id)
    if ticket is None:
        raise Conflict("Thread has no ticket awaiting approval")
    ticket_id = ticket.id

    # Rule 2: checked before the graph is resumed so a rejected payload is never checkpointed.
    if not ctx.roles.intersection(settings.APPROVER_ROLES):
        raise Forbidden("Approver role required")
    if not settings.ALLOW_SELF_APPROVAL and ctx.sub == ticket.created_by:
        raise Forbidden("Self-approval is not allowed")

    # Rule 3: idempotent replay without touching the graph.
    if ticket.status != "pending_approval":
        return _replay_or_conflict(thread_id, ticket, body.decision)

    # Rule 4: best-effort Redis lock; without Redis, FOR UPDATE in finalize keeps it correct.
    redis_client: Any = getattr(request.app.state, "redis", None)
    lock_key = f"lock:approve:{thread_id}"
    lock_token = uuid.uuid4().hex
    locked = False
    if redis_client is not None:
        try:
            locked = bool(
                await redis_client.set(lock_key, lock_token, nx=True, ex=APPROVE_LOCK_TTL_S)
            )
        except (RedisError, OSError) as exc:
            logger.warning("approve_lock_unavailable", error=str(exc))
        else:
            if not locked:
                raise AppError(
                    "approval_in_progress", 409, "Another approval is already in progress"
                )

    try:
        # Re-read under the lock: a concurrent caller may have finalized in the meantime.
        ticket = await _reload_ticket(repo, ticket_id)
        if ticket.status != "pending_approval":
            return _replay_or_conflict(thread_id, ticket, body.decision)

        # Rule 5: resume with the reviewer taken from AuthContext only.
        try:
            await graph.ainvoke(
                Command(
                    resume={
                        "decision": body.decision,
                        "reason": body.reason,
                        "reviewed_by": ctx.sub,
                    }
                ),
                config,
            )
        except Exception:
            current = await _reload_ticket(repo, ticket_id)
            if current.status != "pending_approval":
                return _replay_or_conflict(thread_id, current, body.decision)
            raise

        ticket = await _reload_ticket(repo, ticket_id)
        await session.execute(
            update(ChatThread)
            .where(ChatThread.thread_id == thread_id, ChatThread.tenant_id == ctx.tenant_id)
            .values(pending_ticket_id=None, last_activity_at=datetime.now(UTC))
        )
        await session.commit()
        return _approve_response(thread_id, ticket, replay=False)
    finally:
        if locked:
            try:
                await redis_client.eval(_RELEASE_LOCK_LUA, 1, lock_key, lock_token)
            except (RedisError, OSError) as exc:
                logger.warning("approve_lock_release_failed", error=str(exc))
