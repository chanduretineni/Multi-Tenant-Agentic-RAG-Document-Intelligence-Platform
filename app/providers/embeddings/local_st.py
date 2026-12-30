from __future__ import annotations

import threading
from typing import TYPE_CHECKING, ClassVar

from app.providers.embeddings.base import AsyncEmbedderMixin

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer


class LocalSentenceTransformerEmbedder(AsyncEmbedderMixin):
    """Local SentenceTransformer embedder with thread-safe lazy loading and CPU device pinning."""

    _models: ClassVar[dict[tuple[str, str], SentenceTransformer]] = {}
    _lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        model_name: str = "BAAI/bge-small-en-v1.5",
        dim: int = 384,
        query_prefix: str = "Represent this sentence for searching relevant passages: ",
        batch_size: int = 32,
        device: str = "cpu",
    ) -> None:
        self.model_name = model_name
        self.dim = dim
        self.query_prefix = query_prefix
        self.batch_size = batch_size
        self.device = device

    def _get_model(self) -> SentenceTransformer:
        cache_key = (self.model_name, self.device)
        if cache_key not in self._models:
            with self._lock:
                if cache_key not in self._models:
                    from sentence_transformers import SentenceTransformer

                    self._models[cache_key] = SentenceTransformer(
                        self.model_name,
                        device=self.device,
                    )
        return self._models[cache_key]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._get_model()
        embeddings = model.encode(
            texts,
            batch_size=self.batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return embeddings.tolist()  # type: ignore[no-any-return]

    def embed_query(self, text: str) -> list[float]:
        prefixed = f"{self.query_prefix}{text}" if self.query_prefix else text
        model = self._get_model()
        embeddings = model.encode(
            [prefixed],
            batch_size=1,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return embeddings[0].tolist()  # type: ignore[no-any-return]
