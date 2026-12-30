from __future__ import annotations

import threading
from typing import TYPE_CHECKING, ClassVar

from app.providers.rerank.base import AsyncRerankerMixin

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder


class CrossEncoderReranker(AsyncRerankerMixin):
    """CPU cross-encoder reranker; the model is a lazily loaded, process-wide singleton.

    Scores are raw logits (no sigmoid), so they can be negative.
    """

    _models: ClassVar[dict[tuple[str, str], CrossEncoder]] = {}
    _lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2",
        batch_size: int = 16,
        device: str = "cpu",
    ) -> None:
        self.model_name = model_name
        self.batch_size = batch_size
        self.device = device

    def _get_model(self) -> CrossEncoder:
        cache_key = (self.model_name, self.device)
        if cache_key not in self._models:
            with self._lock:
                if cache_key not in self._models:
                    from sentence_transformers import CrossEncoder

                    self._models[cache_key] = CrossEncoder(self.model_name, device=self.device)
        return self._models[cache_key]

    def rerank(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        import torch

        model = self._get_model()
        scores = model.predict(
            [(query, p) for p in passages],
            batch_size=self.batch_size,
            activation_fn=torch.nn.Identity(),
            show_progress_bar=False,
        )
        return [float(s) for s in scores]
