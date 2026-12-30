from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator

from app.providers.errors import InvalidLLMOutput
from app.providers.llm.base import LLMDelta, Message, SchemaT, Usage, estimate_tokens

_CITATION = re.compile(r"\[([a-z0-9][a-z0-9\-]*):(\d+)\]")
_WORD = re.compile(r"\S+\s*")
INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


async def _sleep_ms(ms: float) -> None:
    """Sleep for *at least* ``ms`` (asyncio.sleep can wake early on coarse timers)."""
    deadline = time.perf_counter() + ms / 1000.0
    while (remaining := deadline - time.perf_counter()) > 0:  # noqa: ASYNC110
        await asyncio.sleep(remaining)


class MockLLM:
    """Deterministic, network-free LLM used for tests, CI and ``--mode mock`` demos."""

    model_name = "mock-llm"

    def __init__(self, ttft_ms: int = 20, token_delay_ms: int = 5) -> None:
        self.ttft_ms = ttft_ms
        self.token_delay_ms = token_delay_ms
        self.json_calls = 0
        self.stream_calls = 0

    @property
    def calls(self) -> int:
        return self.json_calls + self.stream_calls

    @staticmethod
    def _last_user(messages: list[Message]) -> str:
        for m in reversed(messages):
            if m.get("role") == "user":
                return m.get("content", "").strip()
        return ""

    async def chat_json(
        self, messages: list[Message], schema: type[SchemaT], *, max_tokens: int
    ) -> tuple[SchemaT, Usage]:
        self.json_calls += 1
        question = self._last_user(messages)
        fields = set(schema.model_fields)
        payload: dict[str, object]
        if {"intent", "reason"} <= fields:  # RouteDecision
            payload = {"intent": "document_qa", "metric": None, "reason": "mock default route"}
        elif {"title", "description", "severity"} <= fields:  # TicketDraft
            payload = {
                "title": (question or "Compliance issue")[:120],
                "description": (question or "Compliance issue reported via chat.")[:2000],
                "severity": "medium",
                "related_doc_slugs": [],
            }
        elif "sub_queries" in fields or "queries" in fields:  # decomposition
            key = "sub_queries" if "sub_queries" in fields else "queries"
            payload = {key: [question]}
        elif fields == {"answer"}:  # RepairedAnswer: answer from the first allowed label
            payload = {"answer": self.build_answer(messages)}
        else:
            raise InvalidLLMOutput(f"MockLLM has no rule for schema {schema.__name__}")
        result = schema.model_validate(payload)
        prompt_tokens = sum(estimate_tokens(m.get("content", "")) for m in messages)
        return result, Usage(prompt_tokens, estimate_tokens(str(payload)), estimated=True)

    @staticmethod
    def build_answer(messages: list[Message]) -> str:
        """Answer from the first ``[slug:page]``-labelled context chunk, else a refusal marker."""
        text = "\n".join(m.get("content", "") for m in messages if m.get("role") != "assistant")
        match = _CITATION.search(text)
        if match is None:
            return INSUFFICIENT_EVIDENCE
        excerpt = text[match.end() :].strip().split("\n", 1)[0].strip()[:200]
        label = match.group(0)
        if excerpt:
            return f"According to the retrieved context, {excerpt} {label}"
        return f"The retrieved context addresses this topic. {label}"

    async def stream_chat(
        self, messages: list[Message], *, max_tokens: int
    ) -> AsyncIterator[LLMDelta]:
        self.stream_calls += 1
        answer = self.build_answer(messages)
        pieces = _WORD.findall(answer)
        await _sleep_ms(self.ttft_ms)
        for i, piece in enumerate(pieces):
            if i > 0:
                await _sleep_ms(self.token_delay_ms)
            yield LLMDelta(text=piece)
        prompt_tokens = sum(estimate_tokens(m.get("content", "")) for m in messages)
        yield LLMDelta(usage=Usage(prompt_tokens, estimate_tokens(answer), estimated=True))
