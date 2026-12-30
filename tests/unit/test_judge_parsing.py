from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.config import get_settings
from app.providers.errors import InvalidLLMOutput
from app.providers.llm.base import Message, SchemaT, Usage
from app.providers.llm.openai_compat import OpenAICompatLLM
from evals.judge import (
    FaithfulnessVerdict,
    Judge,
    JudgedClaim,
    MockJudgeLLM,
    faithfulness_score,
)

SETTINGS = get_settings().model_copy(
    update={"LLM_PRICE_IN_PER_MTOK": 1.0, "LLM_PRICE_OUT_PER_MTOK": 2.0}
)


def _completion(content: str) -> dict[str, object]:
    return {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": "judge-model",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _http_llm(replies: list[str]) -> tuple[OpenAICompatLLM, list[int]]:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=_completion(replies[min(len(calls), len(replies)) - 1]))

    llm = OpenAICompatLLM(
        model_name="judge-model",
        base_url="http://judge.invalid/v1",
        api_key="k",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return llm, calls


VALID = json.dumps(
    {
        "claims": [
            {"text": "a", "supported": True},
            {"text": "b", "supported": True},
            {"text": "c", "supported": False},
            {"text": "d", "supported": True},
        ]
    }
)


async def test_valid_json_scores_supported_over_total() -> None:
    llm, calls = _http_llm([VALID])
    result = await Judge(llm, SETTINGS, cache_dir=None).faithfulness("answer", ["chunk"])
    assert result.score == 0.75
    assert len(calls) == 1
    assert result.prompt_tokens == 10 and result.completion_tokens == 5
    assert result.usd_cost == pytest.approx((10 * 1.0 + 5 * 2.0) / 1_000_000)


async def test_malformed_json_is_retried_once() -> None:
    llm, calls = _http_llm(["not json at all", VALID])
    judge = Judge(llm, SETTINGS, cache_dir=None)
    result = await judge.faithfulness("answer", ["chunk"])
    assert result.score == 0.75
    assert len(calls) == 2
    assert judge.prompt_tokens == 20  # both attempts are billed


async def test_malformed_twice_is_unscorable_not_an_error() -> None:
    llm, calls = _http_llm(["nope", "still nope"])
    result = await Judge(llm, SETTINGS, cache_dir=None).faithfulness("answer", ["chunk"])
    assert result.score is None
    assert len(calls) == 2


async def test_empty_claims_have_no_score_and_no_division_by_zero() -> None:
    assert faithfulness_score(FaithfulnessVerdict(claims=[])) is None
    llm, _ = _http_llm([json.dumps({"claims": []})])
    result = await Judge(llm, SETTINGS, cache_dir=None).faithfulness("answer", ["chunk"])
    assert result.score is None


def test_score_counts_supported_claims() -> None:
    verdict = FaithfulnessVerdict(
        claims=[JudgedClaim(text="a", supported=False), JudgedClaim(text="b", supported=True)]
    )
    assert faithfulness_score(verdict) == 0.5


async def test_correctness_is_zero_or_one() -> None:
    llm, _ = _http_llm([json.dumps({"correct": True}), json.dumps({"correct": False})])
    judge = Judge(llm, SETTINGS, cache_dir=None)
    assert (await judge.correctness("q", "a", "r")).score == 1.0
    assert (await judge.correctness("q2", "a", "r")).score == 0.0


class _CountingBackend:
    model_name = "counting-judge"

    def __init__(self) -> None:
        self.calls = 0

    async def chat_json(
        self, messages: list[Message], schema: type[SchemaT], *, max_tokens: int
    ) -> tuple[SchemaT, Usage]:
        self.calls += 1
        return schema.model_validate({"claims": [{"text": "x", "supported": True}]}), Usage(7, 3)


def _cache_files(path: Path) -> int:
    return len(list(path.glob("*.json")))


async def test_cache_miss_then_hit(tmp_path: Path) -> None:
    backend = _CountingBackend()
    judge = Judge(backend, SETTINGS, cache_dir=tmp_path)
    first = await judge.faithfulness("answer", ["chunk"])
    second = await judge.faithfulness("answer", ["chunk"])
    assert backend.calls == 1
    assert (first.cached, second.cached) == (False, True)
    assert first.score == second.score == 1.0
    assert second.prompt_tokens == 7  # usage replayed from the cache
    assert judge.cache_hits == 1
    assert _cache_files(tmp_path) == 1

    await judge.faithfulness("another answer", ["chunk"])
    assert backend.calls == 2


async def test_no_cache_dir_always_calls_backend() -> None:
    backend = _CountingBackend()
    judge = Judge(backend, SETTINGS, cache_dir=None)
    await judge.faithfulness("answer", ["chunk"])
    await judge.faithfulness("answer", ["chunk"])
    assert backend.calls == 2


async def test_mock_judge_is_deterministic_and_offline() -> None:
    judge = Judge(MockJudgeLLM(), SETTINGS, cache_dir=None)
    chunks = ["Employees receive twenty five days of annual leave each year."]
    supported = await judge.faithfulness(
        "Employees receive twenty five days of annual leave. [handbook:1]", chunks
    )
    unsupported = await judge.faithfulness("Contractors obtain unlimited sabbatical.", chunks)
    assert supported.score == 1.0
    assert unsupported.score == 0.0
    ok = await judge.correctness(
        "How much leave?", "twenty five days of annual leave", "Twenty five days annual leave"
    )
    assert ok.score == 1.0


async def test_mock_judge_rejects_unknown_schema() -> None:
    from pydantic import BaseModel

    class Other(BaseModel):
        x: int

    with pytest.raises(InvalidLLMOutput):
        await MockJudgeLLM().chat_json([{"role": "user", "content": ""}], Other, max_tokens=8)
