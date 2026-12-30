from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest
from pydantic import BaseModel

from app.providers.errors import (
    InvalidLLMOutput,
    PermanentProviderError,
    TransientProviderError,
)
from app.providers.llm.base import LLMDelta
from app.providers.llm.openai_compat import OpenAICompatLLM

pytestmark = pytest.mark.unit


class Out(BaseModel):
    answer: str
    score: int


def _completion(content: str, usage: dict[str, int] | None = None) -> dict[str, object]:
    body: dict[str, object] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return body


def _llm(handler: Callable[[httpx.Request], httpx.Response]) -> OpenAICompatLLM:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatLLM(
        model_name="m",
        base_url="http://llm.test/v1",
        api_key="k",
        max_retries=0,
        http_client=client,
    )


def _sse(chunks: list[dict[str, object]]) -> httpx.Response:
    payload = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(
        200, content=payload.encode(), headers={"content-type": "text/event-stream"}
    )


def _chunk(text: str | None, usage: dict[str, int] | None = None) -> dict[str, object]:
    chunk: dict[str, object] = {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
        "choices": []
        if text is None
        else [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }
    if usage is not None:
        chunk["usage"] = usage
    return chunk


async def test_chat_json_validates_and_uses_json_object_mode() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        usage = {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}
        return httpx.Response(200, json=_completion('{"answer":"ok","score":3}', usage))

    result, usage = await _llm(handler).chat_json(
        [{"role": "user", "content": "hi"}], Out, max_tokens=50
    )
    assert result == Out(answer="ok", score=3)
    assert (usage.prompt_tokens, usage.completion_tokens, usage.estimated) == (11, 5, False)
    assert len(seen) == 1
    assert seen[0]["response_format"] == {"type": "json_object"}
    assert seen[0]["max_tokens"] == 50
    assert "JSON" in str(seen[0]["messages"])


async def test_chat_json_estimates_usage_when_provider_omits_it() -> None:
    content = '{"answer":"ok","score":3}'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_completion(content))

    _, usage = await _llm(handler).chat_json(
        [{"role": "user", "content": "x" * 400}], Out, max_tokens=50
    )
    assert usage.estimated is True
    assert usage.prompt_tokens >= 100
    assert usage.completion_tokens == len(content) // 4


async def test_chat_json_repairs_once_and_sums_usage() -> None:
    bodies: list[dict[str, object]] = []
    replies = iter(['{"answer": "x"}', '{"answer":"fixed","score":1}'])

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
        return httpx.Response(200, json=_completion(next(replies), usage))

    result, usage = await _llm(handler).chat_json(
        [{"role": "user", "content": "q"}], Out, max_tokens=50
    )
    assert result.answer == "fixed"
    assert len(bodies) == 2
    repair_messages = bodies[1]["messages"]
    assert isinstance(repair_messages, list)
    assert repair_messages[-2] == {"role": "assistant", "content": '{"answer": "x"}'}
    assert "not valid" in repair_messages[-1]["content"]
    assert (usage.prompt_tokens, usage.completion_tokens) == (20, 8)


async def test_chat_json_gives_up_after_one_repair() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_completion("not json at all"))

    with pytest.raises(InvalidLLMOutput):
        await _llm(handler).chat_json([{"role": "user", "content": "q"}], Out, max_tokens=50)
    assert calls == 2


async def test_stream_chat_yields_text_then_provider_usage() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return _sse(
            [
                _chunk("Hel"),
                _chunk("lo"),
                _chunk(None, {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}),
            ]
        )

    llm = _llm(handler)
    deltas: list[LLMDelta] = [
        d async for d in llm.stream_chat([{"role": "user", "content": "hi"}], max_tokens=20)
    ]
    assert [d.text for d in deltas[:-1]] == ["Hel", "lo"]
    assert deltas[-1].text is None
    assert deltas[-1].usage is not None
    assert (deltas[-1].usage.prompt_tokens, deltas[-1].usage.completion_tokens) == (7, 2)
    assert deltas[-1].usage.estimated is False
    assert seen[0]["stream"] is True
    assert seen[0]["stream_options"] == {"include_usage": True}


async def test_stream_chat_estimates_usage_when_provider_omits_it() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _sse([_chunk("a" * 40)])

    llm = _llm(handler)
    deltas = [
        d async for d in llm.stream_chat([{"role": "user", "content": "b" * 80}], max_tokens=20)
    ]
    usage = deltas[-1].usage
    assert usage is not None and usage.estimated is True
    assert usage.completion_tokens == 10
    assert usage.prompt_tokens == 20


@pytest.mark.parametrize(
    ("status", "error_class"),
    [
        (429, TransientProviderError),
        (500, TransientProviderError),
        (503, TransientProviderError),
        (400, PermanentProviderError),
        (401, PermanentProviderError),
    ],
)
async def test_http_errors_are_classified(status: int, error_class: type[Exception]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "nope"}})

    with pytest.raises(error_class):
        await _llm(handler).chat_json([{"role": "user", "content": "q"}], Out, max_tokens=5)

    with pytest.raises(error_class):
        async for _ in _llm(handler).stream_chat([{"role": "user", "content": "q"}], max_tokens=5):
            pass


async def test_connection_error_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(TransientProviderError):
        await _llm(handler).chat_json([{"role": "user", "content": "q"}], Out, max_tokens=5)
