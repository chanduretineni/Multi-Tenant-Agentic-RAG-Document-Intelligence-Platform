from __future__ import annotations

import pytest

from app.config import get_settings
from app.providers.factory import build_llm, build_reranker
from app.providers.llm.mock import MockLLM
from app.providers.rerank.base import Reranker
from app.providers.rerank.cohere import CohereReranker
from app.providers.rerank.cross_encoder import CrossEncoderReranker
from app.providers.rerank.mock import MockReranker
from app.providers.rerank.noop import NoopReranker

pytestmark = pytest.mark.unit

PASSAGES = [
    "Lunch is served in the cafeteria at noon.",
    "Passwords must be rotated every 90 days.",
    "Passwords must be at least 14 characters long.",
]


def test_mock_reranker_scores_token_overlap_aligned_to_input() -> None:
    scores = MockReranker().rerank("passwords rotated 90 days", PASSAGES)
    assert len(scores) == 3
    assert scores[1] > scores[2] > scores[0]
    assert scores == MockReranker().rerank("passwords rotated 90 days", PASSAGES)


def test_mock_reranker_empty_inputs() -> None:
    assert MockReranker().rerank("anything", []) == []
    assert MockReranker().rerank("", PASSAGES) == [0.0, 0.0, 0.0]


async def test_arerank_matches_sync() -> None:
    reranker = MockReranker()
    assert await reranker.arerank("password rotation", PASSAGES) == reranker.rerank(
        "password rotation", PASSAGES
    )


def test_noop_reranker_preserves_input_order() -> None:
    scores = NoopReranker().rerank("q", PASSAGES)
    order = sorted(range(3), key=lambda i: scores[i], reverse=True)
    assert order == [0, 1, 2]


@pytest.mark.parametrize(
    ("provider", "cls"),
    [
        ("mock", MockReranker),
        ("none", NoopReranker),
        ("cross_encoder", CrossEncoderReranker),
        ("cohere", CohereReranker),
    ],
)
def test_build_reranker_for_every_provider(provider: str, cls: type) -> None:
    settings = get_settings().model_copy(
        update={"RERANKER_PROVIDER": provider, "RERANKER_MODEL": "some-model"}
    )
    reranker = build_reranker(settings)
    assert isinstance(reranker, cls)
    assert isinstance(reranker, Reranker)


def test_cross_encoder_does_not_load_model_on_construction() -> None:
    CrossEncoderReranker._models.clear()
    CrossEncoderReranker("cross-encoder/does-not-exist")
    assert CrossEncoderReranker._models == {}


def test_build_llm_mock_honours_settings() -> None:
    settings = get_settings().model_copy(
        update={"LLM_PROVIDER": "mock", "MOCK_LLM_TTFT_MS": 7, "MOCK_LLM_TOKEN_DELAY_MS": 3}
    )
    llm = build_llm(settings)
    assert isinstance(llm, MockLLM)
    assert (llm.ttft_ms, llm.token_delay_ms) == (7, 3)


def test_build_llm_openai_compat_builds_without_network() -> None:
    settings = get_settings().model_copy(
        update={"LLM_PROVIDER": "openai_compat", "LLM_MODEL": "m", "LLM_BASE_URL": "http://x/v1"}
    )
    assert build_llm(settings).model_name == "m"
