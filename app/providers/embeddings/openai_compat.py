from __future__ import annotations

from typing import Any

import openai

from app.providers.embeddings.base import AsyncEmbedderMixin
from app.providers.errors import PermanentProviderError, TransientProviderError


class OpenAICompatEmbedder(AsyncEmbedderMixin):
    """OpenAI-compatible embedding provider with error classification and batching."""

    def __init__(
        self,
        model_name: str = "text-embedding-3-small",
        dim: int = 1536,
        base_url: str | None = None,
        api_key: str | None = None,
        batch_size: int = 32,
    ) -> None:
        self.model_name = model_name
        self.dim = dim
        self.batch_size = batch_size
        self.client = openai.OpenAI(
            base_url=base_url or None,
            api_key=api_key or "no-key",
        )

    def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        if not batch:
            return []
        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "input": batch,
        }
        if "text-embedding-3" in self.model_name and self.dim:
            kwargs["dimensions"] = self.dim

        try:
            response = self.client.embeddings.create(**kwargs)
            sorted_data = sorted(response.data, key=lambda item: item.index)
            return [item.embedding for item in sorted_data]
        except (
            openai.RateLimitError,
            openai.APIConnectionError,
            openai.APITimeoutError,
            openai.InternalServerError,
        ) as e:
            raise TransientProviderError(f"Transient error calling embedding provider: {e}") from e
        except openai.APIStatusError as e:
            if e.status_code >= 500:
                raise TransientProviderError(
                    f"Server 5xx error calling embedding provider ({e.status_code}): {e}"
                ) from e
            raise PermanentProviderError(
                f"Client 4xx error calling embedding provider ({e.status_code}): {e}"
            ) from e
        except openai.APIError as e:
            raise PermanentProviderError(f"Error calling embedding provider: {e}") from e

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        results: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            batch = texts[i : i + self.batch_size]
            results.extend(self._embed_batch(batch))
        return results

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]
