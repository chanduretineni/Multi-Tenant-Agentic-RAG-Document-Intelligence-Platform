from __future__ import annotations

import cohere
import httpx
from cohere.core import ApiError

from app.providers.errors import PermanentProviderError, TransientProviderError
from app.providers.rerank.base import AsyncRerankerMixin


class CohereReranker(AsyncRerankerMixin):
    """Cohere Rerank API (v2). Set ``RERANKER_MODEL`` to a Cohere id, e.g. ``rerank-v5.0-fast``.

    Scores are Cohere's relevance scores (0..1), aligned to the input order.
    """

    def __init__(self, model_name: str, api_key: str, timeout: float = 30.0) -> None:
        self.model_name = model_name
        self._client = cohere.ClientV2(api_key=api_key or "no-key", timeout=timeout)

    def rerank(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        try:
            response = self._client.rerank(
                model=self.model_name,
                query=query,
                documents=passages,
                top_n=len(passages),
            )
        except ApiError as e:
            status = e.status_code or 0
            if status == 429 or status >= 500:
                raise TransientProviderError(f"Cohere rerank error ({status}): {e}") from e
            raise PermanentProviderError(f"Cohere rerank error ({status}): {e}") from e
        except httpx.HTTPError as e:
            raise TransientProviderError(f"Cohere rerank network error: {e}") from e

        scores = [0.0] * len(passages)
        for result in response.results:
            scores[result.index] = float(result.relevance_score)
        return scores
