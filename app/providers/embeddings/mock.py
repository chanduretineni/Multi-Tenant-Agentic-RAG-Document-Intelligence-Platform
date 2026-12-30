from __future__ import annotations

import hashlib
import math
import random

from app.providers.embeddings.base import AsyncEmbedderMixin


class MockEmbedder(AsyncEmbedderMixin):
    """Deterministic hash-seeded unit vector embedder for tests and benchmarks."""

    def __init__(
        self,
        model_name: str = "mock-embedder",
        dim: int = 384,
    ) -> None:
        self.model_name = model_name
        self.dim = dim

    def _embed_single(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        seed = int.from_bytes(digest, byteorder="big")
        rng = random.Random(seed)  # noqa: S311 # PRNG for deterministic unit test vector generation
        raw = [rng.gauss(0.0, 1.0) for _ in range(self.dim)]
        norm = math.sqrt(sum(x * x for x in raw))
        if norm > 0:
            return [x / norm for x in raw]
        inv_sqrt = 1.0 / math.sqrt(self.dim)
        return [inv_sqrt] * self.dim

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_single(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed_single(text)
