from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.schemas import TicketDraft
from app.agent.tools.ticket_repo import TicketRepository
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.core.errors import NotFound, Unauthenticated

pytestmark = pytest.mark.integration

THREAD = uuid.UUID("11111111-1111-1111-1111-111111111111")


def _ctx(tenant: str, sub: str = "alice") -> AuthContext:
    return AuthContext(sub=sub, tenant_id=tenant, roles=frozenset({"employee"}))


def _draft(title: str = "Missing contractor password policy") -> TicketDraft:
    return TicketDraft(
        title=title,
        description="Contractors have no documented password policy.",
        severity="high",
        related_doc_slugs=["acme-information-security-policy"],
    )


@pytest.fixture(autouse=True)
def _seed(sync_engine: Engine) -> Iterator[None]:
    with sync_engine.begin() as conn:
        for tenant in ("acme_corp", "globex_inc"):
            conn.execute(
                text("INSERT INTO tenants (id, name) VALUES (:t, :t)"),
                {"t": tenant},
            )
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


def _ticket_count(sync_engine: Engine) -> int:
    with sync_engine.connect() as conn:
        return int(conn.execute(text("SELECT count(*) FROM compliance_tickets")).scalar_one())


async def test_propose_twice_same_draft_yields_one_row(
    sessions: async_sessionmaker[AsyncSession], sync_engine: Engine
) -> None:
    set_auth_context(_ctx("acme_corp"))
    async with sessions() as s1:
        first = await TicketRepository(s1).propose(THREAD, _draft(), "alice")
    async with sessions() as s2:
        second = await TicketRepository(s2).propose(THREAD, _draft(), "alice")
    assert first.id == second.id
    assert first.ticket_ref == second.ticket_ref
    assert re.fullmatch(r"TKT-[0-9a-f]{8}", first.ticket_ref)
    assert first.status == "pending_approval"
    assert first.reviewed_by is None and first.reviewed_at is None
    assert _ticket_count(sync_engine) == 1


async def test_different_draft_creates_second_ticket(
    sessions: async_sessionmaker[AsyncSession], sync_engine: Engine
) -> None:
    set_auth_context(_ctx("acme_corp"))
    async with sessions() as s:
        repo = TicketRepository(s)
        a = await repo.propose(THREAD, _draft("one"), "alice")
        b = await repo.propose(THREAD, _draft("two"), "alice")
        latest = await repo.get_for_thread(THREAD)
    assert a.id != b.id
    assert latest is not None and latest.id == b.id
    assert _ticket_count(sync_engine) == 2


async def test_other_tenant_cannot_read_or_finalize(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    set_auth_context(_ctx("acme_corp"))
    async with sessions() as s:
        ticket = await TicketRepository(s).propose(THREAD, _draft(), "alice")

    set_auth_context(_ctx("globex_inc", "erin"))
    async with sessions() as s:
        repo = TicketRepository(s)
        assert await repo.get(ticket.id) is None
        assert await repo.get_for_thread(THREAD) is None
        with pytest.raises(NotFound):
            await repo.finalize(ticket.id, "approve", None, "erin")

    set_auth_context(_ctx("acme_corp", "bob"))
    async with sessions() as s:
        again = await TicketRepository(s).get(ticket.id)
    assert again is not None and again.status == "pending_approval"


async def test_finalize_twice_second_is_noop(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    set_auth_context(_ctx("acme_corp"))
    async with sessions() as s:
        ticket = await TicketRepository(s).propose(THREAD, _draft(), "alice")

    set_auth_context(_ctx("acme_corp", "bob"))
    async with sessions() as s:
        done, changed = await TicketRepository(s).finalize(ticket.id, "approve", None, "bob")
    assert changed is True
    assert done.status == "approved"
    assert done.reviewed_by == "bob"
    assert done.reviewed_at is not None

    set_auth_context(_ctx("acme_corp", "carol"))
    async with sessions() as s:
        again, changed2 = await TicketRepository(s).finalize(ticket.id, "reject", "late", "carol")
    assert changed2 is False
    assert again.status == "approved"
    assert again.reviewed_by == "bob"
    assert again.decision_reason is None


async def test_reject_stores_decision_reason(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    set_auth_context(_ctx("acme_corp"))
    async with sessions() as s:
        ticket = await TicketRepository(s).propose(THREAD, _draft(), "alice")
    set_auth_context(_ctx("acme_corp", "bob"))
    async with sessions() as s:
        done, changed = await TicketRepository(s).finalize(
            ticket.id, "reject", "duplicate of TKT-1", "bob"
        )
    assert changed is True
    assert done.status == "rejected"
    assert done.decision_reason == "duplicate of TKT-1"


async def test_concurrent_finalize_exactly_one_wins(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    set_auth_context(_ctx("acme_corp"))
    async with sessions() as s:
        ticket = await TicketRepository(s).propose(THREAD, _draft(), "alice")
    set_auth_context(_ctx("acme_corp", "bob"))

    async def _finalize() -> bool:
        async with sessions() as s:
            _, changed = await TicketRepository(s).finalize(ticket.id, "approve", None, "bob")
            return changed

    results = await asyncio.gather(*[_finalize() for _ in range(5)])
    assert sorted(results) == [False, False, False, False, True]


async def test_repository_requires_auth_context(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    auth_ctx.set(None)
    async with sessions() as s:
        with pytest.raises(Unauthenticated):
            await TicketRepository(s).get(uuid.uuid4())


def test_db_rejects_approved_without_reviewer(sync_engine: Engine) -> None:
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO compliance_tickets (tenant_id, ticket_ref, thread_id, "
                "idempotency_key, title, description, severity, created_by) VALUES "
                "('acme_corp', 'TKT-aaaaaaaa', :th, 'k1', 't', 'd', 'low', 'alice')"
            ),
            {"th": THREAD},
        )
    with pytest.raises(IntegrityError, match="ck_ticket_review_audit"):
        with sync_engine.begin() as conn:
            conn.execute(text("UPDATE compliance_tickets SET status = 'approved'"))
    with pytest.raises(IntegrityError, match="ck_ticket_review_audit"):
        with sync_engine.begin() as conn:
            conn.execute(
                text("UPDATE compliance_tickets SET reviewed_by = 'bob', reviewed_at = now()")
            )


def test_db_enforces_idempotency_unique_and_index(sync_engine: Engine) -> None:
    insert = text(
        "INSERT INTO compliance_tickets (tenant_id, ticket_ref, thread_id, idempotency_key, "
        "title, description, severity, created_by) VALUES "
        "('acme_corp', :ref, :th, 'same', 't', 'd', 'low', 'alice')"
    )
    with sync_engine.begin() as conn:
        conn.execute(insert, {"ref": "TKT-00000001", "th": THREAD})
    with pytest.raises(IntegrityError, match="uq_ticket_idem"):
        with sync_engine.begin() as conn:
            conn.execute(insert, {"ref": "TKT-00000002", "th": THREAD})
    with sync_engine.connect() as conn:
        names = set(
            conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE tablename = 'compliance_tickets'")
            ).scalars()
        )
    assert "ix_tickets_tenant_status" in names


def test_ticket_draft_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        TicketDraft.model_validate(
            {"title": "t", "description": "d", "severity": "low", "tenant_id": "globex_inc"}
        )
