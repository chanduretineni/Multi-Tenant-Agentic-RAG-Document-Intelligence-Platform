from __future__ import annotations

from app.providers.rerank.base import AsyncRerankerMixin


class NoopReranker(AsyncRerankerMixin):
    """Keeps the input order: scores strictly decrease with the passage position."""

    model_name = "none"

    def rerank(self, query: str, passages: list[str]) -> list[float]:
        n = len(passages)
        return [float(n - i) for i in range(n)]
