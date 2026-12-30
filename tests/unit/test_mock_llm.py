from __future__ import annotations

import time

import pytest
from pydantic import BaseModel

from app.agent.schemas import TicketDraft
from app.providers.errors import InvalidLLMOutput
from app.providers.llm.base import LLMClient, LLMDelta
from app.providers.llm.mock import INSUFFICIENT_EVIDENCE, MockLLM

pytestmark = pytest.mark.unit

CONTEXT_PROMPT = [
    {"role": "system", "content": "Answer using the context. Cite as [slug:page]."},
    {
        "role": "user",
        "content": (
            "Context:\n[acme-information-security-policy:3] Passwords must be rotated every 90 "
            "days.\n[acme-information-security-policy:4] Service secrets rotate every 180 days."
            "\n\nQuestion: What is the password rotation interval?"
        ),
    },
]


class _Route(BaseModel):
    intent: str
    metric: str | None = None
    reason: str


class _Subs(BaseModel):
    sub_queries: list[str]


class _Unknown(BaseModel):
    foo: int


async def _collect(llm: MockLLM, messages: list[dict[str, str]]) -> list[LLMDelta]:
    return [d async for d in llm.stream_chat(messages, max_tokens=256)]


def test_mock_llm_satisfies_protocol() -> None:
    assert isinstance(MockLLM(), LLMClient)


async def test_stream_is_deterministic_and_cites_first_chunk() -> None:
    llm = MockLLM(ttft_ms=0, token_delay_ms=0)
    first = await _collect(llm, CONTEXT_PROMPT)
    second = await _collect(llm, CONTEXT_PROMPT)
    assert first == second
    text = "".join(d.text or "" for d in first)
    assert text.endswith("[acme-information-security-policy:3]")
    assert "Passwords must be rotated every 90 days." in text
    assert "[acme-information-security-policy:4]" not in text


async def test_stream_ends_with_single_usage_delta() -> None:
    deltas = await _collect(MockLLM(ttft_ms=0, token_delay_ms=0), CONTEXT_PROMPT)
    assert all(d.usage is None for d in deltas[:-1])
    last = deltas[-1]
    assert last.text is None and last.usage is not None
    assert last.usage.prompt_tokens > 0 and last.usage.completion_tokens > 0


async def test_first_token_not_before_configured_ttft() -> None:
    llm = MockLLM(ttft_ms=60, token_delay_ms=0)
    start = time.perf_counter()
    stream = llm.stream_chat(CONTEXT_PROMPT, max_tokens=64)
    first = await anext(stream)
    elapsed_ms = (time.perf_counter() - start) * 1000
    await stream.aclose()
    assert first.text
    assert elapsed_ms >= 60


async def test_token_delay_is_honoured() -> None:
    llm = MockLLM(ttft_ms=0, token_delay_ms=15)
    start = time.perf_counter()
    deltas = await _collect(llm, CONTEXT_PROMPT)
    elapsed_ms = (time.perf_counter() - start) * 1000
    n_text = sum(1 for d in deltas if d.text)
    assert n_text > 3
    assert elapsed_ms >= 15 * (n_text - 1)


async def test_no_context_yields_insufficient_evidence() -> None:
    deltas = await _collect(
        MockLLM(ttft_ms=0, token_delay_ms=0),
        [{"role": "user", "content": "Question: anything? Use [slug:page] style."}],
    )
    assert "".join(d.text or "" for d in deltas) == INSUFFICIENT_EVIDENCE


async def test_chat_json_rules() -> None:
    llm = MockLLM()
    route, usage = await llm.chat_json(
        [{"role": "user", "content": "What is the policy?"}], _Route, max_tokens=64
    )
    assert route.intent == "document_qa" and route.metric is None
    assert usage.estimated is True

    subs, _ = await llm.chat_json(
        [{"role": "user", "content": "What is the policy?"}], _Subs, max_tokens=64
    )
    assert subs.sub_queries == ["What is the policy?"]

    draft, _ = await llm.chat_json(
        [{"role": "user", "content": "Open a ticket: contractors lack a password policy"}],
        TicketDraft,
        max_tokens=64,
    )
    assert draft.title.startswith("Open a ticket")
    assert draft.severity == "medium" and draft.related_doc_slugs == []

    with pytest.raises(InvalidLLMOutput):
        await llm.chat_json([{"role": "user", "content": "x"}], _Unknown, max_tokens=8)


async def test_call_counters() -> None:
    llm = MockLLM(ttft_ms=0, token_delay_ms=0)
    await llm.chat_json([{"role": "user", "content": "q"}], _Subs, max_tokens=8)
    await _collect(llm, CONTEXT_PROMPT)
    assert (llm.json_calls, llm.stream_calls, llm.calls) == (1, 1, 2)
