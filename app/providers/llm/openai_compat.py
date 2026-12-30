from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import openai
from pydantic import ValidationError

from app.config import get_settings
from app.observability.timings import compute_cost
from app.observability.tracing import get_tracer
from app.providers.errors import (
    InvalidLLMOutput,
    PermanentProviderError,
    ProviderError,
    TransientProviderError,
)
from app.providers.llm.base import (
    LLMDelta,
    Message,
    SchemaT,
    Usage,
    estimate_tokens,
)


def classify_openai_error(e: openai.OpenAIError) -> ProviderError:
    if isinstance(
        e,
        (
            openai.RateLimitError,
            openai.APIConnectionError,
            openai.APITimeoutError,
            openai.InternalServerError,
        ),
    ):
        return TransientProviderError(f"Transient error calling LLM provider: {e}")
    if isinstance(e, openai.APIStatusError):
        if e.status_code >= 500 or e.status_code == 429:
            return TransientProviderError(f"LLM provider error ({e.status_code}): {e}")
        return PermanentProviderError(f"LLM provider client error ({e.status_code}): {e}")
    return PermanentProviderError(f"Error calling LLM provider: {e}")


def _generation_usage(usage: Usage) -> dict[str, Any]:
    """Langfuse generation usage/cost fields; ``usd_cost`` from the configured per-MTok prices."""
    usd_cost = compute_cost(usage, get_settings())
    return {
        "usage_details": {"input": usage.prompt_tokens, "output": usage.completion_tokens},
        "cost_details": {"total": usd_cost},
        "metadata": {"usd_cost": usd_cost, "estimated_usage": usage.estimated},
    }


def _prompt_estimate(messages: list[Message]) -> int:
    return sum(estimate_tokens(m.get("content", "")) for m in messages)


class OpenAICompatLLM:
    """Any OpenAI-compatible chat endpoint (OpenAI, xAI, Gemini compat, vLLM, ...).

    Uses only the portable subset: ``response_format={"type": "json_object"}`` for structured
    output and ``stream_options={"include_usage": True}`` for streaming usage.
    """

    def __init__(
        self,
        *,
        model_name: str,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = 60.0,
        max_retries: int = 2,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model_name = model_name
        self._client = openai.AsyncOpenAI(
            base_url=base_url or None,
            api_key=api_key or "no-key",
            timeout=timeout,
            max_retries=max_retries,
            http_client=http_client,
        )

    async def _complete_json(self, messages: list[Message], max_tokens: int) -> tuple[str, Usage]:
        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "temperature": 0,
        }
        with get_tracer().generation("chat_json", self.model_name, messages) as gen:
            try:
                response = await self._client.chat.completions.create(**kwargs)
            except openai.OpenAIError as e:
                raise classify_openai_error(e) from e
            content = (response.choices[0].message.content or "") if response.choices else ""
            if response.usage is not None:
                usage = Usage(response.usage.prompt_tokens, response.usage.completion_tokens)
            else:
                usage = Usage(_prompt_estimate(messages), estimate_tokens(content), estimated=True)
            gen.update(output=content, **_generation_usage(usage))
        return content, usage

    async def chat_json(
        self, messages: list[Message], schema: type[SchemaT], *, max_tokens: int
    ) -> tuple[SchemaT, Usage]:
        instruction = (
            "Respond with a single JSON object (no prose, no code fences) that conforms to "
            "this JSON Schema:\n" + json.dumps(schema.model_json_schema())
        )
        base: list[Message] = [{"role": "system", "content": instruction}, *messages]
        content, usage = await self._complete_json(base, max_tokens)
        try:
            return schema.model_validate_json(content), usage
        except ValidationError as first:
            problems = str(first.errors(include_url=False, include_input=False))[:500]
            repair: list[Message] = [
                *base,
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": (
                        f"Your previous reply was not valid ({problems}). Reply again with only "
                        "a corrected JSON object that conforms to the schema."
                    ),
                },
            ]
        content2, usage2 = await self._complete_json(repair, max_tokens)
        total = Usage(
            usage.prompt_tokens + usage2.prompt_tokens,
            usage.completion_tokens + usage2.completion_tokens,
            estimated=usage.estimated or usage2.estimated,
        )
        try:
            return schema.model_validate_json(content2), total
        except ValidationError as second:
            raise InvalidLLMOutput(
                f"LLM output failed {schema.__name__} validation after one repair retry"
            ) from second

    async def stream_chat(
        self, messages: list[Message], *, max_tokens: int
    ) -> AsyncIterator[LLMDelta]:
        parts: list[str] = []
        usage: Usage | None = None
        first_delta_at: datetime | None = None
        with get_tracer().generation("stream_chat", self.model_name, messages) as gen:
            try:
                kwargs: dict[str, Any] = {
                    "model": self.model_name,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
                stream = await self._client.chat.completions.create(**kwargs)
                async for chunk in stream:
                    if chunk.usage is not None:
                        usage = Usage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens)
                    for choice in chunk.choices:
                        piece = choice.delta.content
                        if piece:
                            if first_delta_at is None:
                                first_delta_at = datetime.now(UTC)
                            parts.append(piece)
                            yield LLMDelta(text=piece)
            except openai.OpenAIError as e:
                raise classify_openai_error(e) from e
            if usage is None:
                usage = Usage(
                    _prompt_estimate(messages), estimate_tokens("".join(parts)), estimated=True
                )
            gen.update(
                output="".join(parts),
                completion_start_time=first_delta_at,
                **_generation_usage(usage),
            )
        yield LLMDelta(usage=usage)
