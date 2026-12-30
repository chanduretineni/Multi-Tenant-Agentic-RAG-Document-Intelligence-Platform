from __future__ import annotations

import pytest

from app.providers.rerank.cross_encoder import CrossEncoderReranker

pytestmark = pytest.mark.slow  # downloads/loads a real model; excluded from `-m integration`


def test_real_cross_encoder_orders_on_topic_above_off_topic() -> None:
    reranker = CrossEncoderReranker()
    query = "How often must passwords be rotated?"
    passages = [
        "The cafeteria serves lunch between noon and 2 pm on weekdays.",
        "Passwords must be rotated every 90 days and be at least 14 characters long.",
    ]
    scores = reranker.rerank(query, passages)
    assert len(scores) == 2
    assert scores[1] > scores[0]
    assert scores == reranker.rerank(query, passages)  # deterministic, singleton reused


async def test_arerank_and_empty_input() -> None:
    reranker = CrossEncoderReranker()
    assert reranker.rerank("q", []) == []
    scores = await reranker.arerank("password rotation", ["Passwords rotate every 90 days."])
    assert len(scores) == 1
