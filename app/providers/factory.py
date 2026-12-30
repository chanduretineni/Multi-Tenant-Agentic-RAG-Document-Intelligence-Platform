from __future__ import annotations

from app.config import Settings, get_settings
from app.providers.embeddings.base import Embedder
from app.providers.embeddings.local_st import LocalSentenceTransformerEmbedder
from app.providers.embeddings.mock import MockEmbedder
from app.providers.embeddings.openai_compat import OpenAICompatEmbedder
from app.providers.llm.base import LLMClient
from app.providers.llm.mock import MockLLM
from app.providers.llm.openai_compat import OpenAICompatLLM
from app.providers.rerank.base import Reranker
from app.providers.rerank.cross_encoder import CrossEncoderReranker
from app.providers.rerank.mock import MockReranker
from app.providers.rerank.noop import NoopReranker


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


def build_reranker(settings: Settings | None = None) -> Reranker:
    """Builds the reranker selected by ``RERANKER_PROVIDER`` (no model is loaded until used)."""
    cfg = settings or get_settings()

    if cfg.RERANKER_PROVIDER == "cross_encoder":
        return CrossEncoderReranker(model_name=cfg.RERANKER_MODEL)
    if cfg.RERANKER_PROVIDER == "cohere":
        from app.providers.rerank.cohere import CohereReranker  # optional `cohere` extra

        return CohereReranker(model_name=cfg.RERANKER_MODEL, api_key=cfg.COHERE_API_KEY)
    if cfg.RERANKER_PROVIDER == "none":
        return NoopReranker()
    if cfg.RERANKER_PROVIDER == "mock":
        return MockReranker()
    raise ValueError(f"Unsupported RERANKER_PROVIDER: {cfg.RERANKER_PROVIDER}")


def build_llm(settings: Settings | None = None) -> LLMClient:
    """Builds the chat LLM selected by ``LLM_PROVIDER``."""
    cfg = settings or get_settings()

    if cfg.LLM_PROVIDER == "openai_compat":
        return OpenAICompatLLM(
            model_name=cfg.LLM_MODEL,
            base_url=cfg.LLM_BASE_URL or None,
            api_key=cfg.LLM_API_KEY or None,
        )
    if cfg.LLM_PROVIDER == "mock":
        return MockLLM(ttft_ms=cfg.MOCK_LLM_TTFT_MS, token_delay_ms=cfg.MOCK_LLM_TOKEN_DELAY_MS)
    raise ValueError(f"Unsupported LLM_PROVIDER: {cfg.LLM_PROVIDER}")
