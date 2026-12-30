from __future__ import annotations

import re

from app.providers.rerank.base import AsyncRerankerMixin

_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


class MockReranker(AsyncRerankerMixin):
    """Deterministic score: fraction of query tokens that occur in the passage."""

    model_name = "mock-reranker"

    def rerank(self, query: str, passages: list[str]) -> list[float]:
        q = _tokens(query)
        if not q:
            return [0.0] * len(passages)
        return [len(q & _tokens(p)) / len(q) for p in passages]
