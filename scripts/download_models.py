"""Pre-download embedding and reranker model weights for offline execution."""

from __future__ import annotations

import os

import structlog

logger = structlog.get_logger(__name__)

EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
RERANKER_MODEL = os.getenv("RERANKER_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")


def download_models() -> None:
    logger.info("downloading_embedding_model", model=EMBEDDING_MODEL)
    from sentence_transformers import CrossEncoder, SentenceTransformer

    SentenceTransformer(EMBEDDING_MODEL, device="cpu")
    logger.info("embedding_model_downloaded", model=EMBEDDING_MODEL)

    logger.info("downloading_reranker_model", model=RERANKER_MODEL)
    CrossEncoder(RERANKER_MODEL, device="cpu")
    logger.info("reranker_model_downloaded", model=RERANKER_MODEL)


if __name__ == "__main__":
    download_models()
