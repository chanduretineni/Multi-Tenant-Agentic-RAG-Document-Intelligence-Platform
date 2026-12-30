from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.schemas import TicketDraft
from app.agent.tools.ticket_tool import finalize_ticket, propose_ticket
from app.config import Settings, get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.core.errors import Forbidden, NotFound, ValidationFailed

pytestmark = pytest.mark.integration

THREAD = uuid.UUID("22222222-2222-2222-2222-222222222222")
SETTINGS = get_settings()


def _as(tenant: str, sub: str, *roles: str) -> None:
    set_auth_context(AuthContext(sub=sub, tenant_id=tenant, roles=frozenset(roles)))


def _draft(slugs: list[str] | None = None) -> TicketDraft:
    return TicketDraft(
        title="Missing policy",
        description="No documented policy.",
        severity="high",
        related_doc_slugs=["handbook"] if slugs is None else slugs,
    )


@pytest.fixture(autouse=True)
def _seed(sync_engine: Engine) -> Iterator[None]:
    with sync_engine.begin() as conn:
        for tenant in ("acme_corp", "globex_inc"):
            conn.execute(text("INSERT INTO tenants (id, name) VALUES (:t, :t)"), {"t": tenant})
        conn.execute(
            text(
                "INSERT INTO chat_threads (thread_id, tenant_id, created_by) "
                "VALUES (:th, 'acme_corp', 'alice')"
            ),
            {"th": THREAD},
        )
    yield
    auth_ctx.set(None)


@pytest.fixture
async def sessions(async_engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    yield async_sessionmaker(async_engine, expire_on_commit=False)


def _ticket_count(engine: Engine) -> int:
    with engine.connect() as conn:
        return int(conn.execute(text("SELECT count(*) FROM compliance_tickets")).scalar_one())


async def test_propose_rejects_unretrieved_slugs(
    sessions: async_sessionmaker[AsyncSession], sync_engine: Engine
) -> None:
    _as("acme_corp", "alice", "employee")
    async with sessions() as s:
        with pytest.raises(ValidationFailed):
            await propose_ticket(s, THREAD, _draft(["handbook", "secret"]), ["handbook"])
    assert _ticket_count(sync_engine) == 0


async def test_propose_and_finalize_happy_path(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _as("acme_corp", "alice", "employee")
    async with sessions() as s:
        ticket = await propose_ticket(s, THREAD, _draft(), {"handbook", "other"})
    assert ticket.status == "pending_approval"
    assert ticket.created_by == "alice"
    assert ticket.related_doc_slugs == ["handbook"]

    _as("acme_corp", "bob", "hr_admin")
    async with sessions() as s:
        done, changed = await finalize_ticket(s, ticket.id, "approve", None, SETTINGS)
    assert changed and done.status == "approved" and done.reviewed_by == "bob"

    async with sessions() as s:
        again, changed = await finalize_ticket(s, ticket.id, "reject", "late", SETTINGS)
    assert not changed and again.status == "approved"


async def test_propose_without_slugs_is_allowed(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _as("acme_corp", "alice", "employee")
    async with sessions() as s:
        ticket = await propose_ticket(s, THREAD, _draft([]), [])
    assert ticket.related_doc_slugs == []


async def test_finalize_requires_approver_role(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _as("acme_corp", "alice", "employee")
    async with sessions() as s:
        ticket = await propose_ticket(s, THREAD, _draft(), ["handbook"])
    _as("acme_corp", "carol", "employee")
    async with sessions() as s:
        with pytest.raises(Forbidden):
            await finalize_ticket(s, ticket.id, "approve", None, SETTINGS)
    async with sessions() as s:
        assert (
            await finalize_ticket(
                s,
                ticket.id,
                "reject",
                "no",
                SETTINGS.model_copy(update={"APPROVER_ROLES": frozenset({"employee"})}),
            )
        )[0].status == "rejected"


async def test_self_approval_blocked_unless_allowed(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _as("acme_corp", "alice", "hr_admin")
    async with sessions() as s:
        ticket = await propose_ticket(s, THREAD, _draft(), ["handbook"])
    assert SETTINGS.ALLOW_SELF_APPROVAL is False
    async with sessions() as s:
        with pytest.raises(Forbidden):
            await finalize_ticket(s, ticket.id, "approve", None, SETTINGS)

    permissive: Settings = SETTINGS.model_copy(update={"ALLOW_SELF_APPROVAL": True})
    async with sessions() as s:
        done, changed = await finalize_ticket(s, ticket.id, "approve", None, permissive)
    assert changed and done.reviewed_by == "alice"


async def test_cross_tenant_and_unknown_ticket_not_found(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _as("acme_corp", "alice", "employee")
    async with sessions() as s:
        ticket = await propose_ticket(s, THREAD, _draft(), ["handbook"])
    _as("globex_inc", "mallory", "hr_admin")
    async with sessions() as s:
        with pytest.raises(NotFound):
            await finalize_ticket(s, ticket.id, "approve", None, SETTINGS)
    async with sessions() as s:
        with pytest.raises(NotFound):
            await finalize_ticket(s, uuid.uuid4(), "approve", None, SETTINGS)
