from __future__ import annotations

from app.config import Settings, get_settings
from app.providers.embeddings.base import Embedder
from app.providers.embeddings.local_st import LocalSentenceTransformerEmbedder
from app.providers.embeddings.mock import MockEmbedder
from app.providers.embeddings.openai_compat import OpenAICompatEmbedder


def build_embedder(settings: Settings | None = None) -> Embedder:
    """Builds and returns an Embedder instance configured from application settings."""
    cfg = settings or get_settings()

    if cfg.EMBEDDING_PROVIDER == "local":
        return LocalSentenceTransformerEmbedder(
            model_name=cfg.EMBEDDING_MODEL,
            dim=cfg.EMBEDDING_DIM,
            query_prefix=cfg.EMBEDDING_QUERY_PREFIX,
            batch_size=cfg.EMBED_BATCH_SIZE,
        )
    if cfg.EMBEDDING_PROVIDER == "openai":
        return OpenAICompatEmbedder(
            model_name=cfg.EMBEDDING_MODEL,
            dim=cfg.EMBEDDING_DIM,
            base_url=cfg.LLM_BASE_URL or None,
            api_key=cfg.LLM_API_KEY or None,
            batch_size=cfg.EMBED_BATCH_SIZE,
        )
    if cfg.EMBEDDING_PROVIDER == "mock":
        return MockEmbedder(
            model_name=cfg.EMBEDDING_MODEL,
            dim=cfg.EMBEDDING_DIM,
        )
    raise ValueError(f"Unsupported EMBEDDING_PROVIDER: {cfg.EMBEDDING_PROVIDER}")
