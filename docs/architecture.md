# Architecture & Design Decisions

This document describes the system topology, asynchronous/synchronous isolation boundaries, ingestion state machine, hybrid retrieval pipeline, LangGraph HITL agent flow, security boundaries, and the 5 Architecture Decision Records (ADRs).

---

## 1. End-to-End System & Network Topology

```mermaid
flowchart LR
    Client["Client: curl, SSE CLI, Locust"] --> API["FastAPI (asyncpg)"]
    subgraph API_Layer["FastAPI Process"]
        MW["Pure ASGI Middleware: request_id, JWT/API-Key, AuthContext"]
        RL["Lua Token-Bucket Rate Limiter"]
        R_DOC["Documents & Jobs Routers"]
        R_CHAT["Chat Router: SSE & Approve"]
        R_RET["Retrieval Debug Router"]
        AG["LangGraph Agent Graph"]
        RS["RetrievalService & ChunkRepository"]
    end
    API --> MW --> RL
    RL --> R_DOC
    RL --> R_CHAT
    RL --> R_RET
    R_CHAT --> AG --> RS
    R_RET --> RS
    RS -->|"cache-aside + ver"| CACHE[("Redis db1: Cache & Rate Limit")]
    RL --> CACHE
    RS -->|"SQL ACL + HNSW + GIN"| PG[("PostgreSQL 16 + pgvector")]
    AG -->|"AsyncPostgresSaver"| PG
    R_DOC -->|"stream upload"| S3[("S3 / MinIO")]
    R_DOC -->|"txn insert"| PG
    R_DOC -->|"apply_async after commit"| BROKER[("Redis db0: Celery Broker")]
    BROKER --> WORKER["Celery Worker (sync psycopg, boto3, embedder)"]
    BEAT["Celery Beat Reconciler"] --> BROKER
    BEAT --> PG
    WORKER --> S3
    WORKER --> PG
    WORKER -->|"INCR rag:tenant:ver"| CACHE
    AG --> LLM["LLM: OpenAI-compat or Mock"]
    RS --> EMB["Embedder: bge-small / OpenAI / Mock"]
    RS --> RR["Reranker: MiniLM / Cohere / Mock"]
    API_Layer --> LF["Langfuse & Structlog JSON"]
    WORKER --> LF
```

### Hard Engineering Boundaries

1. **Sync vs Async Isolation:** `app/db/session_async.py` (`asyncpg`) is imported only by `app/api`, `app/agent`, `app/retrieval`, and `app/auth`. `app/db/session_sync.py` (`psycopg`) is imported only by `app/worker`, `app/ingestion`, and `scripts/`. Calling `asyncio.run()` inside `app/worker` or `app/ingestion` is prohibited and enforced by `tests/unit/test_import_boundaries.py`.
2. **SQL-Level ACL Only:** Only `app/retrieval/repository.py::ChunkRepository` queries `chunks` for search, reading `tenant_id` and `roles` strictly from `app/core/context.py::get_auth_context()`. `tenant_id` and `roles` are never passed as LLM tool arguments and never filtered in Python post-retrieval.
3. **Deterministic Guardrails:** Auth, RBAC, rate limiting, idempotency, refusal thresholds, citation validation, and write execution live strictly in Python/Redis/SQL—never in prompts.

---

## 2. Fault-Tolerant Ingestion & Job State Machine

Uploads compute SHA-256 while streaming to S3/MinIO, then insert the `documents` row and a `PENDING` `ingestion_jobs` row in a single PostgreSQL transaction before calling `apply_async`. Every state transition uses compare-and-set (`UPDATE ... WHERE id=:id AND status = ANY(:from)`), making duplicate Celery deliveries and reconciler sweeps idempotent.

```mermaid
stateDiagram-v2
    [*] --> PENDING: upload txn commit
    PENDING --> QUEUED: apply_async ok (CAS)
    QUEUED --> PROCESSING: worker claim (CAS)
    PROCESSING --> COMPLETED: chunks committed + INCR ver
    PROCESSING --> FAILED: attempt error or stale heartbeat
    FAILED --> QUEUED: transient error and retries left
    FAILED --> DLQ: permanent error or retries exhausted
    DLQ --> PENDING: POST /jobs/{id}/replay
    COMPLETED --> [*]
```

### Celery Beat Reconciler Sweeps

`reconcile_stale_jobs` runs every `RECONCILER_INTERVAL_S` (default `60s`) and performs five bounded sweeps:
1. Re-enqueues `PENDING` jobs older than `PENDING_STALE_S` (`60s`) where `apply_async` failed after DB commit.
2. Re-enqueues `QUEUED` jobs older than `QUEUED_STALE_S` (`900s`) lost in the broker.
3. Fails `PROCESSING` jobs whose `heartbeat_at` is older than `PROCESSING_STALE_S` (`600s`, e.g., worker `kill -9`).
4. Re-schedules `FAILED` jobs with remaining retries older than `FAILED_STALE_S` (`300s`).
5. Retries `INCR rag:{tenant}:ver` for `COMPLETED` jobs where `cache_invalidated_at IS NULL` (e.g., transient Redis outage at commit time).

---

## 3. Hybrid Retrieval Query Flow

```mermaid
flowchart LR
    Q["User Query"] --> CTX["Read AuthContext (tenant_id, roles)"]
    CTX --> CACHE{"Redis db1 Cache Hit?"}
    CACHE -->|"hit"| RET["Return Cached RetrievalResult"]
    CACHE -->|"miss"| EMB["Embed Query (asyncio.to_thread)"]
    EMB --> SQL["Single Parameterized SQL Transaction"]
    subgraph PG_TXN["PostgreSQL Transaction"]
        SET["SET LOCAL hnsw.iterative_scan = relaxed_order"]
        VEC["CTE vec: HNSW Cosine + ACL WHERE"]
        FTS["CTE fts: GIN tsvector + ts_rank_cd + ACL WHERE"]
        RRF["Full Outer Join + RRF 1/(60+rank)"]
        SET --> VEC --> RRF
        SET --> FTS --> RRF
    end
    SQL --> PG_TXN --> RR["Cross-Encoder Rerank (top 30 -> top 5)"]
    RR --> STORE["Write Redis Cache (TTL +-10%)"] --> RET
```

---

## 4. Stateful LangGraph Agent & HITL `interrupt()` Flow

```mermaid
flowchart TD
    START(["POST /api/v1/chat/stream"]) --> RQ["route_query (rules-first + LLM fallback)"]
    RQ -->|"hybrid_rag_retrieval / tenant_stats_lookup"| ET["execute_tools"]
    RQ -->|"actionable_workflow"| ET
    RQ -->|"out_of_scope"| SV["synthesize_and_validate (refusal)"]
    ET -->|"ticket draft proposed"| AA["await_approval: LangGraph interrupt()"]
    ET -->|"read-only tool results"| SV
    AA -->|"POST /chat/{thread_id}/approve (RBAC + CAS)"| EW["execute_write (idempotent ticket insert)"]
    EW --> END_N(["SSE Stream Complete"])
    SV -->|"refusal gate or citation check"| END_N
```

**`interrupt()` Placement Note:** LangGraph re-executes an interrupted node from its start upon resume. To prevent duplicate side effects, `execute_tools` only proposes the ticket draft; `await_approval` calls `interrupt()` with no side effects; and `execute_write` performs the `compliance_tickets` insert with `UNIQUE (tenant_id, idempotency_key)` after `/approve` verifies `APPROVER_ROLES` and `ALLOW_SELF_APPROVAL=false`.

---

## 5. Architecture Decision Records (ADRs)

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

---

## 6. Schema, Indexes & Security Boundaries

- **Core Tables (Alembic `0001`–`0004`):** `tenants`, `api_keys` (short `key_prefix` + HMAC-SHA256 hash), `documents`, `chunks` (denormalized `tenant_id` + `allowed_roles text[]`, `embedding vector(N)`, stored generated `content_tsv`), `ingestion_jobs`, `dead_letter_jobs`, `chat_threads`, and `compliance_tickets` (`UNIQUE (tenant_id, idempotency_key)`).
- **Retrieval Indexes (`0002`):** `ix_chunks_embedding_hnsw` (`USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)`), `ix_chunks_content_tsv` (`USING gin (content_tsv)`), and `ix_chunks_tenant` (`(tenant_id)`).
- **Security Defaults:**
  - JWTs pinned to `HS256` with required `exp` claim.
  - API keys verified via HMAC-SHA256 + `hmac.compare_digest` (never bcrypt).
  - `LANGGRAPH_STRICT_MSGPACK=true` enforced in production (`APP_ENV=prod`).
  - Secrets, raw JWTs, and API keys are never logged or sent to Langfuse traces.

---

## 7. Failure Modes & Handling

| Failure Mode | Handling Mechanism |
|---|---|
| **Redis outage during upload enqueue** | Document + `PENDING` job are already committed in Postgres; Beat reconciler re-enqueues after `PENDING_STALE_S`. |
| **Redis outage during cache invalidation** | Worker leaves `cache_invalidated_at = NULL`; Beat reconciler retries `INCR rag:{tenant}:ver` (bounded staleness <= `CACHE_TTL_SECONDS`). |
| **Redis outage on retrieval cache or rate limiter** | Cache fails open (proceeds to Postgres); rate limiter fails open when `RATE_LIMIT_FAIL_OPEN=true` with `rate_limiter_unavailable` warning. |
| **Worker crash (`kill -9`) mid-ingestion** | `heartbeat_at` stops updating; reconciler transitions job to `FAILED` after `PROCESSING_STALE_S` and schedules retry or DLQ. |
| **Poison / corrupt PDF** | Classified as permanent error or exhausts `INGEST_MAX_RETRIES`; moved atomically to `dead_letter_jobs`, replayable via `POST /api/v1/jobs/{id}/replay`. |
| **Langfuse unreachable or SDK error** | `SafeTracer` catches, logs `tracing_error` warning, and swallows exceptions; request execution and SSE streaming continue unaffected. |
| **Embedding dimension mismatch on deploy** | API and Celery worker fail fast on startup (`verify_embedding_dim`) before serving traffic. |
