from __future__ import annotations

import functools
import os
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Strict msgpack must be exported before any langgraph import can happen
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")


def _parse_roles_input(value: Any) -> frozenset[str]:
    if isinstance(value, str):
        roles = {r.strip() for r in value.split(",") if r.strip()}
        return frozenset(roles)
    if isinstance(value, (set, frozenset, list, tuple)):
        return frozenset(str(r).strip() for r in value if str(r).strip())
    return frozenset()


Roles = Annotated[frozenset[str] | str, BeforeValidator(_parse_roles_input)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- App ---
    APP_ENV: Literal["local", "ci", "prod"] = "local"

    # --- Database ---
    DATABASE_URL_ASYNC: str = "postgresql+asyncpg://rag:rag@localhost:5433/rag"
    DATABASE_URL_SYNC: str = "postgresql+psycopg://rag:rag@localhost:5433/rag"
    LANGGRAPH_DATABASE_URL: str = "postgresql://rag:rag@localhost:5433/rag"
    PGVECTOR_IMAGE: str = "pgvector/pgvector:0.8.7-pg16"
    PGVECTOR_RECOMMENDED_VERSION: str = "0.8.7"

    # --- Redis ---
    REDIS_BROKER_URL: str = "redis://localhost:6380/0"
    REDIS_CACHE_URL: str = "redis://localhost:6380/1"

    # --- S3 / MinIO ---
    S3_ENDPOINT_URL: str = "http://localhost:9000"
    S3_BUCKET: str = "rag-documents"
    S3_REGION: str = "us-east-1"
    S3_ACCESS_KEY: str = "minioadmin"
    S3_SECRET_KEY: str = "minioadmin"  # noqa: S105

    # --- Auth ---
    JWT_SECRET: str = "change-me-change-me-change-me-change-me-jwt"  # noqa: S105
    JWT_ISSUER: str = "rag-platform"
    API_KEY_HMAC_SECRET: str = "change-me-change-me-change-me-change-me-hmac"  # noqa: S105

    # --- RBAC ---
    UPLOAD_ROLES: Roles = frozenset({"hr_admin", "legal"})
    APPROVER_ROLES: Roles = frozenset({"hr_admin", "legal"})
    ALLOW_SELF_APPROVAL: bool = False

    # --- LLM ---
    LLM_PROVIDER: Literal["openai_compat", "mock"] = "mock"
    LLM_BASE_URL: str = ""
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""
    JUDGE_MODEL: str = ""
    LLM_PRICE_IN_PER_MTOK: float = 0.0
    LLM_PRICE_OUT_PER_MTOK: float = 0.0
    MOCK_LLM_TOKEN_DELAY_MS: int = 5
    MOCK_LLM_TTFT_MS: int = 20

    # --- Embeddings ---
    EMBEDDING_PROVIDER: Literal["local", "openai", "mock"] = "local"
    EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    EMBEDDING_DIM: int = 384
    EMBEDDING_QUERY_PREFIX: str = "Represent this sentence for searching relevant passages: "
    EMBED_BATCH_SIZE: int = 32
    STRICT_EMBEDDING_MODEL: bool = True

    # --- Reranker ---
    RERANKER_PROVIDER: Literal["cross_encoder", "cohere", "none", "mock"] = "cross_encoder"
    RERANKER_MODEL: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    COHERE_API_KEY: str = ""

    # --- Retrieval ---
    RETRIEVAL_CANDIDATE_K: int = 50
    RRF_K: int = 60
    RERANK_CANDIDATES: int = 30
    FINAL_TOP_K: int = 5
    HNSW_EF_SEARCH: int = 100
    HNSW_MAX_SCAN_TUPLES: int = 20000

    # --- Agent ---
    AGENT_RETRIEVAL_MODE: Literal[
        "hybrid_rerank", "vector_only", "fts_only", "hybrid_no_rerank"
    ] = "hybrid_rerank"
    REFUSAL_MIN_RERANK_SCORE: float = -100000.0
    REFUSAL_MIN_CHUNKS: int = 1
    MAX_SUBQUERIES: int = 3
    LANGGRAPH_STRICT_MSGPACK: bool = True

    # --- Cache ---
    CACHE_ENABLED: bool = True
    CACHE_TTL_SECONDS: int = 300

    # --- Rate limit ---
    RATE_LIMIT_CAPACITY: int = 60
    RATE_LIMIT_REFILL_PER_SEC: float = 10.0
    RATE_LIMIT_FAIL_OPEN: bool = True
    RATE_COST_CHAT: int = 5
    RATE_COST_SEARCH: int = 1
    RATE_COST_UPLOAD: int = 3

    # --- Ingestion ---
    MAX_UPLOAD_MB: int = 25
    CHUNK_TARGET_CHARS: int = 900
    CHUNK_MAX_CHARS: int = 1400
    CHUNK_OVERLAP_CHARS: int = 120
    INGEST_MAX_RETRIES: int = 5
    INGEST_BACKOFF_BASE_S: float = 5.0
    INGEST_BACKOFF_MAX_S: float = 300.0

    # --- Reconciler ---
    RECONCILER_INTERVAL_S: int = 60
    PENDING_STALE_S: int = 60
    QUEUED_STALE_S: int = 900
    PROCESSING_STALE_S: int = 600
    FAILED_STALE_S: int = 300

    # --- Observability ---
    LANGFUSE_ENABLED: bool = False
    LANGFUSE_HOST: str = ""
    LANGFUSE_PUBLIC_KEY: str = ""
    LANGFUSE_SECRET_KEY: str = ""
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = True

    @field_validator("JWT_SECRET", "API_KEY_HMAC_SECRET")
    @classmethod
    def _validate_secrets(cls, value: str, info: Any) -> str:
        if len(value) < 32:
            raise ValueError(f"{info.field_name} must be at least 32 characters long")
        return value

    @field_validator("EMBEDDING_DIM")
    @classmethod
    def _validate_embedding_dim(cls, value: int) -> int:
        allowed = {384, 768, 1024, 1536}
        if value not in allowed:
            raise ValueError(f"EMBEDDING_DIM must be one of {sorted(allowed)}, got {value}")
        if value > 2000:
            raise ValueError(f"EMBEDDING_DIM cannot exceed 2000, got {value}")
        return value

    @model_validator(mode="after")
    def _validate_langgraph_strict_msgpack(self) -> Settings:
        if self.APP_ENV == "prod" and not self.LANGGRAPH_STRICT_MSGPACK:
            raise ValueError("LANGGRAPH_STRICT_MSGPACK must be true when APP_ENV == 'prod'")
        os.environ["LANGGRAPH_STRICT_MSGPACK"] = (
            "true" if self.LANGGRAPH_STRICT_MSGPACK else "false"
        )
        return self


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    os.environ["LANGGRAPH_STRICT_MSGPACK"] = (
        "true" if settings.LANGGRAPH_STRICT_MSGPACK else "false"
    )
    return settings
