from __future__ import annotations

import asyncio
from typing import Protocol, runtime_checkable


class AsyncRerankerMixin:
    """Provides ``arerank`` by offloading the sync ``rerank`` to a worker thread."""

    def rerank(self, query: str, passages: list[str]) -> list[float]:
        raise NotImplementedError

    async def arerank(self, query: str, passages: list[str]) -> list[float]:
        return await asyncio.to_thread(self.rerank, query, passages)


@runtime_checkable
class Reranker(Protocol):
    model_name: str

    def rerank(self, query: str, passages: list[str]) -> list[float]:
        """Return one relevance score per passage, aligned to the input order."""
        ...

    async def arerank(self, query: str, passages: list[str]) -> list[float]: ...
