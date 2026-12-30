# 01 — Architecture and Schema

Multi-Tenant Agentic RAG & Document Intelligence Platform. This file is the source of truth for architecture, schema, contracts and ADRs. Phase files `02`, `03`, `04` reference section numbers here.

Status legend used across all plan files: `[ ] pending`, `[x] done`.

## 0. Confirmed Decisions (from planning Q&A)

| Topic | Decision |
|---|---|
| LLM client | Provider-agnostic **OpenAI-compatible** client (`base_url` + `api_key`), so OpenAI, xAI/Grok, Gemini (OpenAI-compat endpoint) plug in via env vars. `mock` provider for CI/load tests. |
| Embeddings | `EMBEDDING_PROVIDER=local` default: `BAAI/bge-small-en-v1.5`, `EMBEDDING_DIM=384`. First-class alternative: `openai` + `text-embedding-3-small`, `EMBEDDING_DIM=1536`. Also `mock` (deterministic hash embedder; unit tests only). |
| Dimension policy | Single deploy-time `EMBEDDING_DIM`, read by Alembic when creating `chunks.embedding vector(N)`. Every chunk stores `embedding_model`. Model/dim migration via `scripts/reembed.py`. **Fail-fast startup check** compares active embedder output dim to the DB column dim (API and Celery worker). |
| Reranker | Pluggable. Default local `cross-encoder/ms-marco-MiniLM-L-6-v2`; optional Cohere Rerank (`RERANKER_PROVIDER=cohere`); `none`/`mock` for tests. |
| PDF parser | `pymupdf` (fitz) for per-page text with page numbers; Markdown parsed by heading structure. No OCR in v1. |
| Auth | HS256 JWT (`sub`, `tenant_id`, `roles`, `exp`) **and** `X-API-Key` (table `api_keys`, short `key_prefix` + HMAC-SHA256 hash, `revoked_at`, `expires_at`). Both resolve to one `AuthContext(sub, tenant_id, roles)` in a request-scoped `ContextVar`. Fail closed with `401`. No bcrypt for API keys. |
| HITL write tool | `create_compliance_ticket` → `compliance_tickets` with `UNIQUE (tenant_id, idempotency_key)`. Approve and reject both supported. Audit: `created_by`, `reviewed_by`, `decision_reason`, `status`. |
| Demo corpus | Deterministic PDFs from `scripts/generate_corpus.py` (reportlab), **committed** to `data/demo/`, plus hand-curated `evals/golden_dataset.jsonl` (60–80 rows). Tenants `acme_corp`, `globex_inc`; roles `employee`, `hr_admin`, `legal`. |
| CI | GitHub Actions service containers: `pgvector/pgvector:0.8.7-pg16`, Redis, MinIO. Mock LLM, **real** local embedder + cross-encoder for real Tier-1 Recall@5 / MRR gates. CPU-only PyTorch wheels, `actions/cache` for `~/.cache/huggingface`. |
| Langfuse | Self-hosted via a **separate** compose file (current Langfuse self-host stack is 7 services incl. ClickHouse, MinIO, Redis, Postgres and needs roughly 4 cores / 16 GiB; verified against Langfuse docs). It is optional locally (`--profile`/separate file) and **not** co-hosted on the small AWS instance by default (use Langfuse Cloud there or a dedicated VM). |
| pgvector | Hard startup floor: `vector` extension >= 0.8.0 (iterative scan requires it; app refuses to start below). Recommended: >= `PGVECTOR_RECOMMENDED_VERSION` (0.8.7); below it the app only logs a warning, because managed Postgres (RDS) may lag. Docker image pinned via `PGVECTOR_IMAGE` env (default `pgvector/pgvector:0.8.7-pg16`). Note: pgvector 1.0 turns iterative scans on by default; we still `SET LOCAL hnsw.iterative_scan = relaxed_order` explicitly so behaviour is identical on 0.8.x and 1.x. |
| LangGraph checkpointer | `AsyncPostgresSaver` (same `langgraph-checkpoint-postgres` package as `PostgresSaver`) because FastAPI is async. Needs a psycopg3 `AsyncConnectionPool` with `autocommit=True`, `row_factory=dict_row`. `setup()` creates checkpoint tables outside Alembic. |

## 1. System Architecture

```mermaid
flowchart LR
    Client[Client: curl, SSE CLI, Swagger, Locust] --> API[FastAPI async]
    subgraph API_Layer[FastAPI process]
        MW[Pure ASGI middleware: request_id, auth, AuthContext ContextVar]
        RL[Rate limit dependency]
        R_DOC[documents and jobs routers]
        R_CHAT[chat router SSE and approve]
        R_RET[retrieval debug router]
        AG[LangGraph agent graph]
        RS[RetrievalService]
    end
    API --> MW --> RL
    RL --> R_DOC
    RL --> R_CHAT
    RL --> R_RET
    R_CHAT --> AG
    AG --> RS
    R_RET --> RS
    RS --> CACHE[(Redis db1: cache and version keys)]
    RL --> CACHE
    RS --> PG[(PostgreSQL 16 + pgvector: HNSW, GIN, ACL columns)]
    AG --> CKPT[(Postgres: LangGraph checkpoint tables)]
    R_DOC --> S3[(S3 or MinIO)]
    R_DOC --> PG
    R_DOC -->|apply_async after commit| BROKER[(Redis db0: Celery broker)]
    BROKER --> WORKER[Celery worker: sync psycopg, boto3, sync embedder]
    BEAT[Celery Beat reconciler] --> BROKER
    BEAT --> PG
    WORKER --> S3
    WORKER --> PG
    WORKER -->|INCR tenant version key| CACHE
    AG --> LLM[LLM provider: OpenAI-compatible or mock]
    RS --> EMB[Embedder: local bge or OpenAI or mock]
    RS --> RR[Reranker: cross-encoder or Cohere or none]
    API_Layer --> LF[Langfuse and JSON logs]
    WORKER --> LF
```

Hard boundaries (enforced by tests in phase 02/03):

1. `app/db/session_async.py` (asyncpg) is imported only by `app/api`, `app/agent`, `app/retrieval`, `app/auth`. `app/db/session_sync.py` (psycopg) is imported only by `app/worker`, `app/ingestion`, `scripts/`. A unit test (`tests/unit/test_import_boundaries.py`) fails if `app/worker` or `app/ingestion` imports `asyncpg`, `session_async`, or calls `asyncio.run`.
2. Celery tasks never call `asyncio.run()`; they use sync boto3, sync psycopg SQLAlchemy and a **sync** embedder method.
3. Only `app/retrieval/repository.py::ChunkRepository` may query the `chunks` table. It reads `tenant_id`/`roles` from the `AuthContext` ContextVar itself; callers cannot pass or override them.
4. Auth, RBAC, rate limiting, ACL, idempotency and action execution live in FastAPI/Redis/SQL code. Prompts never carry permission logic.

## 2. Directory Tree (exact)

```
.
├── .env.example
├── .github/workflows/
│   ├── ci.yml                    # Tier 1 PR gate
│   └── nightly-evals.yml         # Tier 2 benchmark harness
├── .gitignore
├── Dockerfile                    # multi-stage, CPU-only torch
├── Makefile                      # up, down, migrate, test, eval-t1, eval-t2, seed, loadtest
├── README.md                     # benchmark table placeholders
├── alembic.ini
├── docker-compose.yml            # postgres, redis, minio, minio-init, migrate, api, worker, beat
├── docker-compose.langfuse.yml   # optional observability stack (separate compose project)
├── docker-compose.loadtest.yml   # mock-provider override for Locust runs
├── pyproject.toml                # deps, ruff, mypy, pytest config
├── requirements/torch-cpu.txt    # pinned CPU-only torch, installed from the PyTorch CPU index
├── app/
│   ├── __init__.py
│   ├── main.py                   # create_app(), lifespan (startup checks, pools, graph)
│   ├── config.py                 # Settings (pydantic-settings), all env vars
│   ├── logging_config.py         # structlog JSON, contextvars binding
│   ├── core/
│   │   ├── context.py            # AuthContext, auth_ctx ContextVar, get_auth_context()
│   │   ├── errors.py             # AppError hierarchy, error -> HTTP mapping
│   │   └── hashing.py            # sha256_stream, roles_hash, normalize_query, id-token normalizer
│   ├── auth/
│   │   ├── jwt_auth.py           # decode/verify HS256, required claims
│   │   ├── api_keys.py           # parse key, HMAC hash, lookup by key_prefix
│   │   ├── middleware.py         # AuthContextMiddleware (pure ASGI), RequestIdMiddleware
│   │   └── deps.py               # require_auth, require_roles(...)
│   ├── db/
│   │   ├── base.py               # DeclarativeBase, naming convention
│   │   ├── models.py             # all ORM models
│   │   ├── session_async.py      # create_async_engine(asyncpg), get_session
│   │   └── session_sync.py       # create_engine(psycopg), session_scope()
│   ├── storage/
│   │   └── s3.py                 # S3Storage (boto3, sync; API wraps with anyio.to_thread)
│   ├── providers/
│   │   ├── factory.py            # build_embedder/llm/reranker from Settings
│   │   ├── startup_checks.py     # verify_embedding_dim, verify_pgvector_version
│   │   ├── embeddings/{base,local_st,openai_compat,mock}.py
│   │   ├── llm/{base,openai_compat,mock}.py
│   │   └── rerank/{base,cross_encoder,cohere,noop,mock}.py
│   ├── ingestion/
│   │   ├── parsers/{pdf_parser,markdown_parser}.py
│   │   ├── chunker.py            # metadata-aware recursive chunker
│   │   ├── id_tokens.py          # extract/normalize policy IDs for FTS
│   │   ├── upload_service.py     # async upload path (hash, S3, txn insert, enqueue)
│   │   └── pipeline.py           # sync process_job(job_id)
│   ├── worker/
│   │   ├── celery_app.py         # Celery config, beat schedule, worker signals
│   │   ├── tasks.py              # ingest_document task
│   │   ├── reconciler.py         # reconcile_stale_jobs task
│   │   └── dlq.py                # move_to_dlq, replay_job
│   ├── retrieval/
│   │   ├── schemas.py            # RetrievalMode, RetrievalHit, RetrievalResult
│   │   ├── sql.py                # HYBRID_SQL, VECTOR_ONLY_SQL (text constants)
│   │   ├── repository.py         # ChunkRepository (ContextVar-scoped ACL)
│   │   └── service.py            # RetrievalService (cache, embed, search, rerank, timings)
│   ├── cache/
│   │   ├── redis_client.py       # async + sync redis factories
│   │   ├── retrieval_cache.py    # version-key cache-aside
│   │   ├── rate_limiter.py       # TokenBucketLimiter
│   │   └── lua/token_bucket.lua
│   ├── agent/
│   │   ├── state.py              # AgentState TypedDict
│   │   ├── schemas.py            # RouteDecision, TicketDraft, AnswerResult, Citation
│   │   ├── graph.py              # build_graph(checkpointer)
│   │   ├── checkpointer.py       # create_pool(), setup()
│   │   ├── nodes/{route_query,execute_tools,await_approval,execute_write,synthesize_and_validate}.py
│   │   ├── tools/{rag_tool,metadata_tool,ticket_tool}.py
│   │   ├── prompts.py            # prompt templates (no permission logic)
│   │   └── streaming.py          # graph events -> SSE events, TTFT tracking
│   ├── observability/
│   │   ├── tracing.py            # Langfuse client wrapper (no-op when disabled)
│   │   └── timings.py            # RequestTimings dataclass, cost calculator
│   └── api/
│       ├── deps.py               # db session, rate limit dependency, providers
│       ├── schemas.py            # request/response Pydantic models
│       └── routers/{documents,jobs,chat,retrieval,health}.py
├── migrations/
│   ├── env.py                    # reads Settings.sync URL and EMBEDDING_DIM
│   └── versions/
│       ├── 0001_extensions_and_core_tables.py
│       ├── 0002_chunks_and_indexes.py
│       ├── 0003_jobs_dlq.py
│       └── 0004_tickets_and_threads.py
├── scripts/
│   ├── issue_token.py            # mint dev JWT
│   ├── create_api_key.py         # create API key row, print plaintext once
│   ├── make_fixtures.py          # tiny deterministic test PDFs/MD in tests/fixtures
│   ├── download_models.py        # pre-download bge-small + MiniLM weights (Docker build, CI)
│   ├── generate_corpus.py        # deterministic PDFs (reportlab); content in scripts/corpus/
│   ├── seed_demo.py              # tenants, keys, ingestion, guided walkthrough
│   ├── reembed.py                # model/dim migration
│   ├── init_checkpointer.py      # AsyncPostgresSaver.setup()
│   ├── explain_retrieval.py      # EXPLAIN ANALYZE of retrieval SQL
│   ├── chat_cli.py               # SSE CLI client (+ approve subcommand)
│   ├── smoke_phase1.sh           # phase 1 curl smoke test
│   ├── load_synthetic_corpus.py  # bulk synthetic chunks for load tests
│   ├── bench_toggle.py           # HNSW on/off, cache flush for benchmarks
│   ├── summarize_locust.py       # Locust CSV -> Markdown table
│   ├── aws_preflight.py          # deployment preflight checks
│   └── aws_smoke.sh              # post-deploy smoke test
├── data/demo/
│   ├── acme_corp/*.pdf
│   ├── globex_inc/*.pdf
│   └── manifest.json             # slug, tenant, allowed_roles, page_count, sha256
├── evals/
│   ├── golden_dataset.jsonl
│   ├── schema.py                 # GoldenEntry pydantic model + validator
│   ├── validate_golden.py        # label validation against data/demo/manifest.json
│   ├── calibrate.py              # measures baseline, writes thresholds.json
│   ├── compare.py                # report-vs-baseline regression check
│   ├── runner.py                 # tier1 / tier2 entrypoints
│   ├── metrics.py                # recall_at_k, mrr, refusal_acc, citation_acc
│   ├── judge.py                  # LLM-as-judge faithfulness
│   ├── thresholds.json          # Tier-1 gate thresholds
│   └── reports/                  # versioned JSON/MD (gitignored except .gitkeep and baseline)
├── loadtests/
│   ├── locustfile.py
│   └── README.md
├── docs/
│   ├── architecture.md           # Mermaid + 5 ADRs (from section 9 below)
│   ├── aws-deployment.md
│   └── benchmarks.md
├── infra/aws/
│   ├── compose.prod.yml
│   ├── iam-policy.json
│   └── nginx.conf
└── tests/
    ├── conftest.py
    ├── unit/
    ├── integration/
    └── evals/                    # Tier-1 eval pytest wrappers (marker: tier1_eval)
```


## 3. Configuration (all env vars, `app/config.py`)

| Group | Variable | Default | Notes |
|---|---|---|---|
| App | `APP_ENV` | `local` | `local` / `ci` / `prod` |
| DB | `DATABASE_URL_ASYNC` | `postgresql+asyncpg://rag:rag@postgres:5432/rag` | FastAPI only |
| DB | `DATABASE_URL_SYNC` | `postgresql+psycopg://rag:rag@postgres:5432/rag` | Celery, Alembic, scripts |
| DB | `LANGGRAPH_DATABASE_URL` | `postgresql://rag:rag@postgres:5432/rag` | psycopg3 conninfo for checkpointer pool |
| Redis | `REDIS_BROKER_URL` | `redis://redis:6379/0` | Celery broker |
| Redis | `REDIS_CACHE_URL` | `redis://redis:6379/1` | cache, versions, limiter, locks |
| S3 | `S3_ENDPOINT_URL` | `http://minio:9000` | empty on AWS (use IAM role) |
| S3 | `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | `rag-documents`, `us-east-1`, `minioadmin`, `minioadmin` | |
| Auth | `JWT_SECRET`, `JWT_ISSUER`, `API_KEY_HMAC_SECRET` | none (required) | min 32 bytes each, validated at startup |
| RBAC | `UPLOAD_ROLES`, `APPROVER_ROLES`, `ALLOW_SELF_APPROVAL` | `hr_admin,legal` / `hr_admin,legal` / `false` | |
| LLM | `LLM_PROVIDER` | `openai_compat` | `openai_compat` or `mock` |
| LLM | `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `JUDGE_MODEL` | | any OpenAI-compatible endpoint |
| LLM | `LLM_PRICE_IN_PER_MTOK`, `LLM_PRICE_OUT_PER_MTOK` | `0` | USD per 1M tokens for cost tracking |
| Mock | `MOCK_LLM_TOKEN_DELAY_MS`, `MOCK_LLM_TTFT_MS` | `5`, `20` | simulated streaming |
| Embed | `EMBEDDING_PROVIDER` | `local` | `local` / `openai` / `mock` |
| Embed | `EMBEDDING_MODEL`, `EMBEDDING_DIM` | `BAAI/bge-small-en-v1.5`, `384` | OpenAI: `text-embedding-3-small`, `1536` |
| Embed | `EMBEDDING_QUERY_PREFIX`, `EMBED_BATCH_SIZE` | bge instruction prefix, `32` | |
| Embed | `STRICT_EMBEDDING_MODEL` | `true` | startup fails if `chunks.embedding_model` has values different from active model |
| Rerank | `RERANKER_PROVIDER`, `RERANKER_MODEL`, `COHERE_API_KEY` | `cross_encoder`, `cross-encoder/ms-marco-MiniLM-L-6-v2`, | `none` / `mock` available |
| Retrieval | `RETRIEVAL_CANDIDATE_K`, `RRF_K`, `RERANK_CANDIDATES`, `FINAL_TOP_K` | `50`, `60`, `30`, `5` | |
| Retrieval | `HNSW_EF_SEARCH`, `HNSW_MAX_SCAN_TUPLES` | `100`, `20000` | applied per query via `set_config(..., true)` |
| Agent | `LANGGRAPH_STRICT_MSGPACK` | `true` | restricts checkpoint msgpack deserialization to allow-listed types; set in `Settings`, `.env.example` and compose env, and exported to `os.environ` before `langgraph` is imported; graph state uses plain dict/str/number types only; must be `true` when `APP_ENV=prod` |
| Infra | `PGVECTOR_IMAGE` | `pgvector/pgvector:0.8.7-pg16` | compose image tag (compose-level variable) |
| Infra | `PGVECTOR_RECOMMENDED_VERSION` | `0.8.7` | startup warns (not fails) below this; hard floor stays 0.8.0 |
| Agent | `AGENT_RETRIEVAL_MODE` | `hybrid_rerank` | override for evals |
| Agent | `REFUSAL_MIN_RERANK_SCORE`, `REFUSAL_MIN_CHUNKS` | calibrated in P3-T03 | deterministic refusal gate |
| Agent | `MAX_SUBQUERIES` | `3` | bounded multi-hop decomposition |
| Cache | `CACHE_ENABLED`, `CACHE_TTL_SECONDS` | `true`, `300` | ±10% jitter |
| Rate limit | `RATE_LIMIT_CAPACITY`, `RATE_LIMIT_REFILL_PER_SEC`, `RATE_LIMIT_FAIL_OPEN` | `60`, `10`, `true` | per tenant bucket |
| Rate limit | `RATE_COST_CHAT`, `RATE_COST_SEARCH`, `RATE_COST_UPLOAD` | `5`, `1`, `3` | tokens per call |
| Ingestion | `MAX_UPLOAD_MB`, `CHUNK_TARGET_CHARS`, `CHUNK_MAX_CHARS`, `CHUNK_OVERLAP_CHARS` | `25`, `900`, `1400`, `120` | |
| Ingestion | `INGEST_MAX_RETRIES`, `INGEST_BACKOFF_BASE_S`, `INGEST_BACKOFF_MAX_S` | `5`, `5`, `300` | |
| Reconciler | `RECONCILER_INTERVAL_S`, `PENDING_STALE_S`, `QUEUED_STALE_S`, `PROCESSING_STALE_S`, `FAILED_STALE_S` | `60`, `60`, `900`, `600`, `300` | |
| Obs | `LANGFUSE_ENABLED`, `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | `false` | no-op when disabled |
| Obs | `LOG_LEVEL`, `LOG_JSON` | `INFO`, `true` | |

## 4. PostgreSQL Schema

Conventions: `uuid` PKs via `gen_random_uuid()`, `timestamptz` everywhere, `tenant_id text` is a human-readable slug (`acme_corp`) so golden data, logs and fixtures stay readable. Alembic `0001` runs `CREATE EXTENSION IF NOT EXISTS vector;`.

### 4.1 Tables

```sql
-- 0001
CREATE TABLE tenants (
  id          text PRIMARY KEY CHECK (id ~ '^[a-z0-9_]{3,64}$'),
  name        text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_keys (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   text NOT NULL REFERENCES tenants(id),
  sub         text NOT NULL,
  roles       text[] NOT NULL CHECK (cardinality(roles) > 0),
  key_prefix  text NOT NULL,                 -- 8 chars, indexed lookup + logs
  key_hash    bytea NOT NULL,                -- HMAC-SHA256(API_KEY_HMAC_SECRET, full_key)
  expires_at  timestamptz,
  revoked_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_api_keys_prefix UNIQUE (key_prefix)
);

CREATE TABLE documents (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      text NOT NULL REFERENCES tenants(id),
  slug           text NOT NULL,              -- stable citation id, e.g. acme-infosec-policy
  title          text NOT NULL,
  filename       text NOT NULL,
  content_type   text NOT NULL CHECK (content_type IN ('application/pdf','text/markdown')),
  size_bytes     bigint NOT NULL,
  sha256         char(64) NOT NULL,
  s3_key         text NOT NULL,              -- {tenant_id}/{sha256}/{filename}
  allowed_roles  text[] NOT NULL CHECK (cardinality(allowed_roles) > 0),
  uploaded_by    text NOT NULL,
  page_count     int,
  embedding_model text,
  ingested_at    timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_documents_tenant_sha UNIQUE (tenant_id, sha256),   -- IDEMPOTENCY
  CONSTRAINT uq_documents_tenant_slug UNIQUE (tenant_id, slug)
);

-- 0003
CREATE TABLE ingestion_jobs (
  id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id            text NOT NULL REFERENCES tenants(id),
  document_id          uuid NOT NULL UNIQUE REFERENCES documents(id) ON DELETE CASCADE,
  status               text NOT NULL DEFAULT 'PENDING'
                       CHECK (status IN ('PENDING','QUEUED','PROCESSING','COMPLETED','FAILED','DLQ')),
  attempts             int NOT NULL DEFAULT 0,
  reconcile_count      int NOT NULL DEFAULT 0,
  last_error           text,
  celery_task_id       text,
  request_id           text,
  queued_at            timestamptz,
  started_at           timestamptz,
  heartbeat_at         timestamptz,
  completed_at         timestamptz,
  cache_invalidated_at timestamptz,          -- set after tenant version key INCR
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_jobs_status_updated ON ingestion_jobs (status, updated_at)
  WHERE status IN ('PENDING','QUEUED','PROCESSING','FAILED');
CREATE INDEX ix_jobs_completed_uninvalidated ON ingestion_jobs (completed_at)
  WHERE status = 'COMPLETED' AND cache_invalidated_at IS NULL;

CREATE TABLE dead_letter_jobs (              -- persistent DLQ (Redis queues are not durable)
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id        uuid NOT NULL REFERENCES ingestion_jobs(id),
  tenant_id     text NOT NULL,
  document_id   uuid NOT NULL,
  error_class   text NOT NULL,
  error_message text NOT NULL,
  traceback     text,
  attempts      int NOT NULL,
  failed_at     timestamptz NOT NULL DEFAULT now(),
  replayed_at   timestamptz,
  replayed_by   text
);
CREATE INDEX ix_dlq_tenant_failed ON dead_letter_jobs (tenant_id, failed_at DESC);

-- 0004
CREATE TABLE chat_threads (
  thread_id         uuid PRIMARY KEY,
  tenant_id         text NOT NULL REFERENCES tenants(id),
  created_by        text NOT NULL,
  pending_ticket_id uuid,
  created_at        timestamptz NOT NULL DEFAULT now(),
  last_activity_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE compliance_tickets (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tenants(id),
  ticket_ref       text NOT NULL,             -- TKT-<8 hex>
  thread_id        uuid NOT NULL REFERENCES chat_threads(thread_id),
  idempotency_key  text NOT NULL,             -- sha256(tenant|thread|tool|canonical args)
  title            text NOT NULL,
  description      text NOT NULL,
  severity         text NOT NULL CHECK (severity IN ('low','medium','high','critical')),
  related_doc_slugs text[] NOT NULL DEFAULT '{}',
  status           text NOT NULL DEFAULT 'pending_approval'
                   CHECK (status IN ('pending_approval','approved','rejected')),
  created_by       text NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  reviewed_by      text,
  reviewed_at      timestamptz,
  decision_reason  text,
  CONSTRAINT uq_ticket_idem UNIQUE (tenant_id, idempotency_key),
  CONSTRAINT uq_ticket_ref UNIQUE (tenant_id, ticket_ref),
  CONSTRAINT ck_ticket_review_audit CHECK (
    (status = 'pending_approval' AND reviewed_by IS NULL AND reviewed_at IS NULL)
    OR (status <> 'pending_approval' AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)
  )
);
CREATE INDEX ix_tickets_tenant_status ON compliance_tickets (tenant_id, status);
```

### 4.2 `chunks` and retrieval indexes (migration `0002`)

```sql
-- :dim comes from Settings.EMBEDDING_DIM when Alembic runs
CREATE TABLE chunks (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tenants(id),
  document_id      uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  allowed_roles    text[] NOT NULL,          -- denormalized from documents; immutable in v1
  chunk_index      int NOT NULL,
  page_start       int NOT NULL,
  page_end         int NOT NULL,
  section_path     text NOT NULL DEFAULT '',
  content          text NOT NULL,
  token_estimate   int NOT NULL,
  embedding        vector(:dim) NOT NULL,
  embedding_model  text NOT NULL,
  content_tsv      tsvector GENERATED ALWAYS AS (
                     setweight(to_tsvector('simple',  coalesce(section_path,'')), 'A') ||
                     setweight(to_tsvector('english', content), 'B')
                   ) STORED,
  CONSTRAINT uq_chunks_doc_idx UNIQUE (document_id, chunk_index),
  CONSTRAINT ck_chunks_pages CHECK (page_start >= 1 AND page_end >= page_start)
);

CREATE INDEX ix_chunks_embedding_hnsw ON chunks
  USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX ix_chunks_content_tsv ON chunks USING gin (content_tsv);
CREATE INDEX ix_chunks_tenant ON chunks (tenant_id);
```

Notes that must be reflected in code/tests:

- `vector` HNSW supports up to 2000 dims, so both 384 and 1536 are valid.
- Denormalizing `tenant_id`/`allowed_roles` onto `chunks` lets ACL be evaluated in the same `WHERE` that drives HNSW/GIN scans without a join. `allowed_roles` is immutable in v1 (no PATCH endpoint); a role-change feature would need an explicit chunk-update path.
- Exact-ID matching (`POL-SEC-014`): Postgres' default parser tokenizes hyphenated IDs in a specific way. Task P1-T08 adds `tests/integration/test_fts_id_tokens.py` which asserts, via `ts_debug`/`@@`, that a query for `POL-SEC-014` matches a chunk containing it and does **not** match `POL-SEC-019`. If the default parse is insufficient, `app/ingestion/id_tokens.py` extracts IDs with a regex and the chunker appends a normalized `POLSEC014` token line to `section_path` metadata (not to displayed content); the same normalizer is applied to query text in `RetrievalService`.
- Lexical ranking is `ts_rank_cd` over a GIN-indexed `tsvector`. This is BM25-*style* lexical scoring, **not** true BM25 (Postgres core has no BM25). ADR-1 states this explicitly.
- Shared HNSW index across tenants: pgvector documents that tenants sharing an approximate index can affect each other's recall/speed. ACL correctness is unaffected (the `WHERE` is exact), but recall can degrade for small tenants; `hnsw.iterative_scan` mitigates this. Scale path (documented only): `PARTITION BY LIST (tenant_id)`.

### 4.3 LangGraph checkpoint tables

Created by `AsyncPostgresSaver.setup()` (tables `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`), run by `scripts/init_checkpointer.py` in the compose `migrate` service after `alembic upgrade head`. They have no tenant column, so thread ownership is enforced via `chat_threads` **and** a `tenant_id` field stored in graph state (both checked in approve; see section 6.5).

### 4.4 Job state machine

| From | To | Trigger | Writer |
|---|---|---|---|
| (new) | `PENDING` | upload txn commit | API |
| `PENDING` | `QUEUED` | `apply_async` succeeded (CAS) | API or reconciler |
| `QUEUED` | `PROCESSING` | worker claim (CAS `WHERE status='QUEUED'`) | worker |
| `PROCESSING` | `COMPLETED` | chunks upserted in one txn | worker |
| `PROCESSING` | `FAILED` | any attempt error, `attempts += 1`, `last_error` set | worker / reconciler (stale heartbeat) |
| `FAILED` | `QUEUED` | retry scheduled (transient error, `attempts < INGEST_MAX_RETRIES`) | worker / reconciler |
| `FAILED` | `DLQ` | permanent error or retries exhausted; `dead_letter_jobs` row inserted in the same txn | worker |
| `DLQ` | `PENDING` | `POST /jobs/{id}/replay` (attempts reset, DLQ row stamped `replayed_at/by`) | API |

All transitions go through one function `transition(session, job_id, from_states, to_state, **fields) -> bool` (compare-and-set `UPDATE ... WHERE id=:id AND status = ANY(:from)`), so duplicate Celery deliveries and reconciler races are harmless.

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> QUEUED: enqueue ok
    QUEUED --> PROCESSING: worker claim
    PROCESSING --> COMPLETED: chunks committed
    PROCESSING --> FAILED: attempt error
    FAILED --> QUEUED: transient and retries left
    FAILED --> DLQ: permanent or exhausted
    DLQ --> PENDING: replay endpoint
    COMPLETED --> [*]
```

## 5. Redis Design

Redis db `0` = Celery broker (Celery-managed keys, `visibility_timeout` raised to 3600 s, `task_acks_late=True`, `worker_prefetch_multiplier=1`). Redis db `1` = application keys below. Braces in key templates are string substitutions, not Redis Cluster hash tags.

| Key | Type | TTL | Purpose |
|---|---|---|---|
| `rag:{tenant}:ver` | string (int) | none | tenant version key; `INCR` when a document finishes ingesting |
| `rag:{tenant}:v{ver}:{roles_sha8}:{mode}:{k}:{qsha16}` | string (JSON) | `CACHE_TTL_SECONDS` ±10% | retrieval result cache-aside |
| `rag:{tenant}:v{ver}:{roles_sha8}:stats:{metric}` | string (JSON) | 60 s | cacheable read-only stats metrics |
| `rl:{tenant}` | hash `tokens`,`ts` | `ceil(capacity/refill)*2` s | token bucket state |
| `lock:approve:{thread_id}` | string | 30 s | avoids concurrent duplicate resume (correctness still guaranteed by DB CAS) |

- `roles_sha8` = first 8 hex of `sha256(",".join(sorted(roles)))`. `qsha16` = first 16 hex of `sha256(normalize_query(q))`, where normalize = NFKC, lowercase, collapse whitespace, strip.
- **Version-key invalidation:** read `ver` (one `GET`), build key, `GET` result. After the ingestion txn commits, the worker `INCR`s the tenant key and stamps `cache_invalidated_at`. If Redis is down at that moment the stamp stays `NULL` and the reconciler retries the `INCR` (sweep #5). Old-version keys are never deleted explicitly; they expire by TTL.
- Cache failures **fail open** (log + proceed uncached). Only retrieval hits and cacheable stats are cached; LLM answers are never cached.

### 5.1 Atomic Lua token bucket (`app/cache/lua/token_bucket.lua`)

```lua
-- KEYS[1] bucket key
-- ARGV[1] capacity, ARGV[2] refill_per_sec, ARGV[3] cost, ARGV[4] ttl_ms
local t = redis.call('TIME')
local now_ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local capacity = tonumber(ARGV[1]); local refill = tonumber(ARGV[2])
local cost = tonumber(ARGV[3]);     local ttl = tonumber(ARGV[4])
local data = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(data[1]); local ts = tonumber(data[2])
if tokens == nil then tokens = capacity; ts = now_ms end
tokens = math.min(capacity, tokens + math.max(0, now_ms - ts) * refill / 1000)
local allowed = 0; local retry_ms = 0
if tokens >= cost then tokens = tokens - cost; allowed = 1
else retry_ms = math.ceil((cost - tokens) / refill * 1000) end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now_ms)
redis.call('PEXPIRE', KEYS[1], ttl)
return {allowed, math.floor(tokens), retry_ms}
```

Server-side `TIME` avoids client clock skew. Registered once via `redis.asyncio.Redis.register_script` (EVALSHA with auto-reload). On `allowed == 0` the dependency raises `RateLimited(retry_after_s = ceil(retry_ms/1000))` → `429` + `Retry-After` header + `X-RateLimit-Remaining`. On Redis error: fail open when `RATE_LIMIT_FAIL_OPEN=true` (logged at WARNING with `rate_limiter_unavailable`).

## 6. API Contracts

Base path `/api/v1`. Auth: `Authorization: Bearer <jwt>` **or** `X-API-Key: rk_<prefix>_<secret>` (exactly one; both or none → `401`). Public: `/healthz`, `/readyz`, `/docs`, `/openapi.json`.

Error envelope (all non-2xx): `{"error": {"code": "string", "message": "string", "request_id": "string"}}`. Codes: `unauthorized` 401, `forbidden` 403, `not_found` 404 (also used for cross-tenant access to avoid existence leaks), `conflict` 409, `payload_too_large` 413, `unsupported_media_type` 415, `validation_error` 422, `rate_limited` 429, `internal` 500, `upstream_unavailable` 503.

### 6.1 `POST /documents` (multipart/form-data)

Fields: `file` (PDF or `.md`), `allowed_roles` (comma-separated, non-empty), `title` (optional). Requires a role in `UPLOAD_ROLES`. `tenant_id` always from `AuthContext`.

`202 Accepted` (new):
```json
{"document_id":"uuid","job_id":"uuid","slug":"acme-infosec-policy","status":"PENDING","duplicate":false}
```
`200 OK` (duplicate `(tenant_id, sha256)`; no reprocessing, no new S3 write required):
```json
{"document_id":"uuid","job_id":"uuid","slug":"acme-infosec-policy","status":"COMPLETED","duplicate":true}
```
Concurrent identical uploads race on `INSERT ... ON CONFLICT (tenant_id, sha256) DO NOTHING RETURNING`; the loser re-selects the winner's row. `status` in the response reflects the job's current state (`QUEUED` if enqueue already happened).

### 6.2 `GET /jobs/{job_id}`
`200`: `{"job_id","document_id","status","attempts","last_error","created_at","updated_at","completed_at"}`. Tenant-scoped; other tenant → `404`.

### 6.3 `POST /jobs/{job_id}/replay`
Requires `UPLOAD_ROLES`. Only valid when `status == 'DLQ'`, else `409 conflict`. `202`: `{"job_id","status":"PENDING"}` then enqueued (`QUEUED`).

### 6.4 `POST /retrieval/search` (debug / eval)
Request: `{"query":"string","mode":"vector_only|hybrid|hybrid_rerank","top_k":5,"use_cache":true}`.
Response `200`:
```json
{"mode":"hybrid_rerank","cache_hit":false,
 "timings":{"embed_ms":12.1,"sql_ms":8.4,"rerank_ms":41.0,"total_ms":63.2},
 "hits":[{"chunk_id":"uuid","doc_slug":"acme-infosec-policy","doc_title":"...","page_start":3,"page_end":3,
          "section_path":"4. Access Control > 4.2 Passwords","score":7.12,"rrf_score":0.0325,
          "vec_rank":2,"fts_rank":1,"content":"..."}]}
```

### 6.5 Chat

`POST /chat/stream` — request `{"message":"string","thread_id":"uuid|null"}`; response `text/event-stream` (`Cache-Control: no-cache`, `X-Accel-Buffering: no`, comment heartbeat `: ping` every 15 s). A new `thread_id` is generated server-side when null and inserted into `chat_threads`. Continuing an existing thread requires `created_by == sub` and `tenant_id` match, and the thread must not be awaiting approval (`409`).

SSE event schema (`event:` name + JSON `data:`; every payload includes `seq` (monotonic int) and `ts` (ISO 8601)):

| event | data fields |
|---|---|
| `thread` | `thread_id`, `request_id` |
| `node_start` | `node` |
| `node_end` | `node`, `duration_ms`, `summary` (e.g. `{"intent":"document_qa"}`) |
| `retrieval` | `mode`, `n_hits`, `cache_hit`, `retrieval_ms`, `rerank_ms`, `top_score` |
| `token` | `text` |
| `citations` | `citations`: `[{"doc":"slug","page":3}]` (validated) |
| `approval_required` | `ticket_id`, `ticket_ref`, `action`:`create_compliance_ticket`, `args`, `approve_url` |
| `final` | `answer`, `citations`, `refused`, `refusal_reason`, `intent`, `answer_changed` (true if validation/repair altered what was streamed; `final.answer` is authoritative), `metrics` (see below) |
| `error` | `code`, `message` |
| `done` | `{}` |

`final.metrics`: `{"ttft_ms","llm_ttft_ms","retrieval_ms","rerank_ms","total_ms","prompt_tokens","completion_tokens","usd_cost","cache_hit"}`. `ttft_ms` = request received → first `token` SSE event written; `llm_ttft_ms` = LLM call start → first LLM delta; `total_ms` = request received → `final` emitted. Refusals produced without an LLM call have `ttft_ms = null`.

`GET /chat/{thread_id}` → `{"thread_id","status":"idle|awaiting_approval|running","pending_ticket":{...}|null}`; other tenant → `404`.

`POST /chat/{thread_id}/approve` — request `{"decision":"approve|reject","reason":"string|null"}`; `200`:
```json
{"thread_id":"uuid","ticket":{"ticket_id":"uuid","ticket_ref":"TKT-1a2b3c4d","status":"approved",
 "created_by":"alice","reviewed_by":"bob","decision_reason":null,"reviewed_at":"..."},
 "message":"Ticket TKT-1a2b3c4d created.","idempotent_replay":false}
```
Rules (all deterministic, in `app/api/routers/chat.py` + `app/agent/nodes/execute_write.py`):
1. Look up `chat_threads` by `thread_id`; if missing **or** `tenant_id != ctx.tenant_id` → `404`. Additionally read checkpoint state and assert `state["tenant_id"] == ctx.tenant_id` (defense in depth against checkpoint/thread-table drift).
2. Caller must hold a role in `APPROVER_ROLES` (`403`); if `ALLOW_SELF_APPROVAL=false` and `ctx.sub == ticket.created_by` → `403`.
3. If ticket `status != pending_approval`: same decision → `200` with `idempotent_replay=true` and stored result; different decision → `409`.
4. Else take `lock:approve:{thread_id}` (`SET NX EX 30`; if held → `409 approval_in_progress`), resume the graph with `Command(resume={"decision","reason","reviewed_by": ctx.sub})`. `reviewed_by` is always taken from `AuthContext`, never from the body or the model.
5. `execute_write` finalizes with `SELECT ... FOR UPDATE` on the ticket and only transitions from `pending_approval`; a second finisher becomes a no-op returning the stored row.

### 6.6 Health
`GET /healthz` (liveness, no deps). `GET /readyz` checks Postgres, Redis, S3 bucket, and that startup checks (pgvector >= 0.8.0, embedding-dim match) passed.

## 7. Auth Design (`app/auth/*`)

- `AuthContext` is a frozen dataclass `(sub: str, tenant_id: str, roles: frozenset[str])`, stored in `auth_ctx: ContextVar[AuthContext | None]` (`app/core/context.py`). `get_auth_context()` raises `Unauthenticated` when unset.
- `AuthContextMiddleware` is a **pure ASGI** middleware (not `BaseHTTPMiddleware`, which interferes with `StreamingResponse` and context propagation). It resolves credentials, sets the ContextVar with `token = auth_ctx.set(ctx)`, binds `tenant_id`/`sub` into structlog contextvars, and resets in `finally`. Missing/invalid/expired/revoked → writes a `401` JSON response directly. `RequestIdMiddleware` runs first (accepts `X-Request-ID` or generates one; echoes it in the response).
- JWT: `jwt.decode(token, JWT_SECRET, algorithms=["HS256"], options={"require": ["exp","sub","tenant_id","roles"]}, issuer=JWT_ISSUER)`; no leeway; `roles` must be a non-empty list of `^[a-z_]{2,32}$` strings; algorithm is pinned (no `none`, no alg confusion).
- API key format: `rk_<prefix8>_<secret43>` (secret from `secrets.token_urlsafe(32)`). Lookup by unique `key_prefix`; verify `hmac.compare_digest(stored_hash, HMAC_SHA256(API_KEY_HMAC_SECRET, full_key))`; check `revoked_at IS NULL` and `expires_at IS NULL OR expires_at > now()`. Unknown prefix still performs a dummy HMAC compare to avoid a trivial timing oracle. HMAC (not bcrypt) because keys are 256-bit random; keeps auth O(microseconds) under Locust.
- Celery tasks do not use the ContextVar; they receive `tenant_id` explicitly (from the job row). LangGraph nodes run in the request's asyncio context, so the ContextVar is visible; graph state additionally stores `tenant_id` and `sub` (never roles; roles are always read live from the current request's `AuthContext`, so a checkpoint cannot replay stale privileges) and every node asserts `state.tenant_id == get_auth_context().tenant_id`.

## 8. Retrieval SQL (single parameterized query; `app/retrieval/sql.py`)

Executed inside one transaction: first `SELECT set_config('hnsw.iterative_scan','relaxed_order', true), set_config('hnsw.ef_search', :ef, true), set_config('hnsw.max_scan_tuples', :mst, true)` (equivalent to `SET LOCAL`, but bindable), then the query.

```sql
WITH vec AS MATERIALIZED (
  SELECT id, ROW_NUMBER() OVER (ORDER BY dist) AS rnk
  FROM (
    SELECT c.id, c.embedding <=> CAST(:qvec AS vector) AS dist
    FROM chunks c
    WHERE c.tenant_id = :tenant_id AND c.allowed_roles && CAST(:roles AS text[])
    ORDER BY c.embedding <=> CAST(:qvec AS vector)
    LIMIT :cand_k
  ) s
),
fts AS MATERIALIZED (
  SELECT id, ROW_NUMBER() OVER (ORDER BY score DESC, id) AS rnk
  FROM (
    SELECT c.id, ts_rank_cd(c.content_tsv, q.tsq) AS score
    FROM chunks c, (SELECT to_tsquery('english', :tsq) AS tsq) q
    WHERE c.tenant_id = :tenant_id AND c.allowed_roles && CAST(:roles AS text[])
      AND c.content_tsv @@ q.tsq
    ORDER BY score DESC
    LIMIT :cand_k
  ) s
),
fused AS (
  SELECT COALESCE(v.id, f.id) AS id,
         COALESCE(1.0 / (:rrf_k + v.rnk), 0) + COALESCE(1.0 / (:rrf_k + f.rnk), 0) AS rrf_score,
         v.rnk AS vec_rank, f.rnk AS fts_rank
  FROM vec v FULL OUTER JOIN fts f ON v.id = f.id
)
SELECT c.id, c.document_id, d.slug, d.title, c.page_start, c.page_end, c.section_path, c.content,
       fused.rrf_score, fused.vec_rank, fused.fts_rank
FROM fused
JOIN chunks c ON c.id = fused.id
JOIN documents d ON d.id = c.document_id
WHERE c.tenant_id = :tenant_id AND c.allowed_roles && CAST(:roles AS text[])   -- re-asserted on fetch
ORDER BY fused.rrf_score DESC, c.id
LIMIT :top_n;
```

Design points (each must be covered by a test or EXPLAIN check):
- ACL predicates sit inside both candidate subqueries **before** distance/ts_rank scoring and again on the final fetch. No Python-side permission filtering exists anywhere.
- The distance `ORDER BY` uses the raw operator expression (required for index use). The `ROW_NUMBER()` is computed in an **outer** query over the `LIMIT`ed rows so the window function cannot defeat the index scan. `MATERIALIZED` CTEs plus the outer re-sort give strict ordering even though `relaxed_order` may return slightly out-of-order rows.
- `VECTOR_ONLY_SQL` is the `vec` CTE alone (same ACL, same settings). `hybrid` returns RRF top `FINAL_TOP_K`. `hybrid_rerank` fetches `RERANK_CANDIDATES` rows and the `Reranker` rescoring picks the top `FINAL_TOP_K`.
- `:tsq` is built in Python by `build_or_tsquery(query)`: tokenize to `[A-Za-z0-9][A-Za-z0-9_\-]*`, drop empty tokens, join with ` | `. Only whitelisted characters reach `to_tsquery`, so tsquery syntax injection is impossible (unit-tested). OR semantics (not `websearch_to_tsquery`'s AND) so natural-language questions do not return zero rows.
- `:qvec` is passed as the text form `'[0.1,0.2,...]'` and cast, which avoids registering an asyncpg codec.

## 9. Architecture Decision Records (copied into `docs/architecture.md` in P3-T07)

### ADR-1: Hybrid RRF + `hnsw.iterative_scan`
- **Context:** Filtered HNSW queries (tenant + role predicates) can return fewer than `LIMIT` rows because the index scan stops before enough rows pass the filter. Pure vector search also misses exact IDs/acronyms (`POL-SEC-014`).
- **Decision:** One SQL statement runs a vector candidate set (HNSW, cosine) and a lexical candidate set (GIN `tsvector`, `ts_rank_cd`) with identical ACL predicates, fuses by Reciprocal Rank Fusion (`1/(k+rank)`, `k=60`), then reranks the fused top N with a cross-encoder. Set `hnsw.iterative_scan = relaxed_order` per transaction (pgvector >= 0.8.0) so filtered scans keep walking the graph until enough rows are found, bounded by `hnsw.max_scan_tuples`.
- **Consequences:** Good recall under restrictive filters; ordering is re-established by the materialized CTE. `ts_rank_cd` is lexical ranking, not BM25. Shared index across tenants can affect small-tenant recall (pgvector multitenancy note); scale path is list partitioning by `tenant_id`.
- **Alternatives rejected:** App-side RRF (two round trips, tempts post-filtering), per-tenant indexes (operational cost), dedicated vector DB (extra system, no SQL-level ACL join).

### ADR-2: Sync Celery workers vs async FastAPI
- **Context:** FastAPI is async; ingestion is CPU/IO-bound (PDF parsing, embedding, boto3).
- **Decision:** FastAPI uses SQLAlchemy async + `asyncpg`. Celery uses a separate sync SQLAlchemy engine (`psycopg`), boto3, and sync embedder calls. `asyncio.run()` inside tasks is banned and tested.
- **Consequences:** Two engine factories and a driver pair to maintain; no event-loop-in-worker bugs, simple retry semantics, prefork-safe model loading (`worker_process_init`). CPU-bound embedding is also moved off the API event loop (`asyncio.to_thread` for query embedding).
- **Alternatives rejected:** `asyncio.run()` wrappers (loop lifecycle bugs), async workers (arq/taskiq) — not requested and less standard in hiring signals.

### ADR-3: Version-key cache invalidation
- **Context:** Cached retrieval results become stale when new documents finish ingesting; deleting keys by pattern (`SCAN`) is O(N) and racy.
- **Decision:** Embed a per-tenant integer version in every cache key; `INCR rag:{tenant}:ver` after ingestion commit. Old keys age out via TTL. Role-set hash in the key prevents cross-role leakage. A reconciler sweep retries `INCR` if Redis was unavailable.
- **Consequences:** O(1) invalidation, no scans, bounded staleness (<= TTL on missed INCR). Slight extra GET per lookup. Memory held until TTL.
- **Alternatives rejected:** Pattern-delete, global flush, short TTL only.

### ADR-4: Transactional job reconciler + persistent DLQ
- **Context:** Commit-then-enqueue can lose the task (Redis outage, API crash); Redis queues are not durable; workers can die mid-job.
- **Decision:** Job rows are the source of truth, written in the same transaction as the document. Enqueue happens after commit with a CAS `PENDING→QUEUED`. A Celery Beat reconciler re-enqueues stale `PENDING`/`QUEUED`/`FAILED` jobs, fails stale `PROCESSING` jobs by heartbeat, and retries missed cache invalidations. Retries use exponential backoff with jitter; permanent errors or exhausted retries are written to `dead_letter_jobs` (Postgres) and can be replayed via the API. Every transition is a compare-and-set, and the task claim is a CAS, so duplicate delivery is harmless.
- **Consequences:** At-least-once execution with idempotent effects (chunk replace in one txn). Reconciler adds a periodic query (partial indexes keep it cheap).
- **Alternatives rejected:** Transactional outbox + relay process (heavier), relying on Celery acks alone (loses tasks pre-publish).

### ADR-5: Deterministic backend guardrails vs prompting
- **Context:** Prompt-based "you may only access tenant X" is not a security boundary; LLM output is untrusted.
- **Decision:** Tenant/role scoping comes from `AuthContext` in a ContextVar and is injected into SQL by `ChunkRepository`; the LLM never sees or supplies `tenant_id`/roles. Tool access, argument schemas (Pydantic), rate limits, refusal thresholds, citation validation, approver roles and write idempotency are enforced in code. The only write tool is gated by LangGraph `interrupt()` plus a deterministic approver check; reviewer identity comes from auth, not the model.
- **Consequences:** Prompt injection can degrade answer quality but cannot widen data access or perform unapproved writes. Slightly more code than a prompt-only design; fully unit-testable.
- **Alternatives rejected:** Prompt-level ACL instructions, post-retrieval Python filtering, LLM-selected tenant parameters.

## 10. Spec Clarifications and Deliberate Deviations

1. **`interrupt()` placement:** LangGraph re-executes the interrupted node from its beginning on resume. So `execute_tools` only *proposes* the ticket (idempotent upsert); a dedicated `await_approval` node calls `interrupt()` with no side effects before it; `execute_write` performs the write. Functionally this is the requested "execute_tools + interrupt + execute with idempotency key" flow, split for correctness.
2. `PostgresSaver` → `AsyncPostgresSaver` (async FastAPI), same package and tables.
3. `route_query` is rules-first (high-precision regex/keywords) with an LLM classifier fallback. Tier-1 tool-routing checks exercise the deterministic path with the mock LLM; Tier-2 measures live-LLM routing accuracy.
4. Duplicate upload returns `200` (existing document/job) rather than `202`, because nothing was accepted for processing.
5. Markdown has no pages: all Markdown chunks use `page = 1`; section path carries location. Citations still use `[slug:1]`.
6. `pymupdf` is AGPL-3.0 (commercial license available). Acceptable for a portfolio project; noted in README. Parser sits behind a small `Parser` protocol so `pypdf` can replace it.
7. Golden dataset adds two optional fields beyond the requested schema: `forbidden_doc_ids` (required for `acl_blocked`) and `evidence_anchor` (substring that must appear on the expected page; used to auto-validate labels).
8. Tier-1 numeric thresholds are **not guessed**; P3-T03 calibrates them from a measured baseline run and commits `evals/thresholds.json`.
