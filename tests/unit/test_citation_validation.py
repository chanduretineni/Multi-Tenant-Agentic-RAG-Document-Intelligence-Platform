from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.agent.graph import AgentDeps
from app.agent.nodes.citations import validate_citations
from app.agent.nodes.synthesize_and_validate import make_synthesize_and_validate
from app.agent.schemas import Citation, RepairedAnswer
from app.config import get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.providers.llm.base import LLMDelta, Message, SchemaT, Usage
from app.providers.llm.mock import MockLLM

HITS = [
    {"doc_slug": "handbook", "page_start": 2, "page_end": 3, "content": "Leave is 25 days."},
    {"doc_slug": "security-policy", "page_start": 1, "page_end": 1, "content": "Rotate keys."},
]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Leave is 25 days [handbook:2].", [Citation(doc="handbook", page=2)]),
        (
            "A [handbook:3] and B [security-policy:1] and again [handbook:3].",
            [Citation(doc="handbook", page=3), Citation(doc="security-policy", page=1)],
        ),
        ("Hallucinated source [ghost-doc:1].", None),
        ("Page outside every chunk range [handbook:4].", None),
        ("Right page, wrong document [security-policy:2].", None),
        ("One valid [handbook:2] and one invalid [handbook:9].", None),
        ("No citations at all.", None),
        ("Malformed [Handbook:2] and [handbook 2].", None),
    ],
)
def test_validate_citations(text: str, expected: list[Citation] | None) -> None:
    assert validate_citations(text, HITS) == expected


class _Llm(MockLLM):
    """MockLLM whose streamed answer is scripted; repair uses MockLLM unless overridden."""

    def __init__(self, stream_text: str, repair_text: str | None = None) -> None:
        super().__init__(ttft_ms=0, token_delay_ms=0)
        self.stream_text = stream_text
        self.repair_text = repair_text

    async def stream_chat(
        self, messages: list[Message], *, max_tokens: int
    ) -> AsyncIterator[LLMDelta]:
        self.stream_calls += 1
        for piece in self.stream_text.split(" "):
            yield LLMDelta(text=piece + " ")
        yield LLMDelta(usage=Usage(1, 1, estimated=True))

    async def chat_json(
        self, messages: list[Message], schema: type[SchemaT], *, max_tokens: int
    ) -> tuple[SchemaT, Usage]:
        if self.repair_text is None:
            return await super().chat_json(messages, schema, max_tokens=max_tokens)
        self.json_calls += 1
        return schema.model_validate(RepairedAnswer(answer=self.repair_text).model_dump()), Usage(
            1, 1, estimated=True
        )


async def _run(llm: _Llm, **state: Any) -> dict[str, Any]:
    set_auth_context(AuthContext(sub="alice", tenant_id="acme_corp", roles=frozenset({"employee"})))
    deps = AgentDeps(llm=llm, retrieval=None, session_factory=None, settings=get_settings())  # type: ignore[arg-type]
    node = make_synthesize_and_validate(deps)
    base: dict[str, Any] = {
        "tenant_id": "acme_corp",
        "intent": "document_qa",
        "question": "How many leave days?",
        "retrieved": HITS,
        "top_score": 1.0,
    }
    try:
        return await node({**base, **state})  # type: ignore[arg-type]
    finally:
        auth_ctx.set(None)


async def test_valid_answer_is_kept() -> None:
    llm = _Llm("Leave is 25 days [handbook:2].")
    out = await _run(llm)
    assert out["answer"]["refused"] is False
    assert out["answer"]["citations"] == [{"doc": "handbook", "page": 2}]
    assert out["answer_changed"] is False
    assert llm.json_calls == 0


async def test_invalid_citation_is_repaired_once() -> None:
    llm = _Llm("Leave is 25 days [ghost-doc:1].")
    out = await _run(llm)
    assert llm.json_calls == 1
    assert out["answer"]["refused"] is False
    assert out["answer"]["citations"][0]["doc"] == "handbook"
    assert out["answer_changed"] is True


async def test_failed_repair_refuses() -> None:
    llm = _Llm("Leave is 25 days [handbook:9].", repair_text="Still wrong [ghost-doc:1].")
    out = await _run(llm)
    assert llm.json_calls == 1
    assert out["answer"]["refused"] is True
    assert out["answer"]["refusal_reason"] == "citation_validation_failed"
    assert out["answer_changed"] is True


async def test_model_declined() -> None:
    llm = _Llm("INSUFFICIENT_EVIDENCE")
    out = await _run(llm)
    assert out["answer"]["refusal_reason"] == "model_declined"
    assert llm.json_calls == 0
    assert out["answer_changed"] is False


@pytest.mark.parametrize(
    "state",
    [
        {"retrieved": [], "top_score": None},
        {"retrieved": HITS, "top_score": None},
    ],
)
async def test_gate_refuses_without_llm(state: dict[str, Any]) -> None:
    llm = _Llm("never used [handbook:2]")
    out = await _run(llm, **state)
    assert out["answer"]["refusal_reason"] == "insufficient_evidence"
    assert llm.calls == 0
