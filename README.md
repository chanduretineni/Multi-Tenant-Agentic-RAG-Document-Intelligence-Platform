# Multi-Tenant Agentic RAG Platform

A production-grade, multi-tenant Agentic RAG and Document Intelligence platform built with FastAPI, PostgreSQL 16 + `pgvector`, Celery, Redis, MinIO/S3, and LangGraph. It combines SQL-level tenant/role ACL enforcement, hybrid vector + lexical RRF retrieval with cross-encoder reranking, fault-tolerant document ingestion with a transactional job reconciler and persistent DLQ, Redis version-keyed caching and Lua token-bucket rate limiting, and a stateful LangGraph agent with human-in-the-loop (HITL) `interrupt()` approval.

## What This Demonstrates

- **Stateful LangGraph Agent & HITL `interrupt()`:** Deterministic rules-first + LLM-fallback routing (`route_query -> execute_tools -> await_approval -> execute_write | synthesize_and_validate`), SSE token streaming with TTFT tracking, citation validation, and an idempotent, tenant-safe `/chat/{thread_id}/approve` workflow backed by `AsyncPostgresSaver`.
- **SQL-Level `ContextVar` ACLs & Hybrid Retrieval:** `ChunkRepository` reads `tenant_id` and `roles` exclusively from a request-scoped `ContextVar`—never from LLM tool arguments or post-retrieval Python filtering. Single-query CTEs fuse `pgvector` HNSW cosine search (`SET LOCAL hnsw.iterative_scan = relaxed_order`) and GIN `tsvector` lexical search via Reciprocal Rank Fusion (`k=60`), followed by cross-encoder reranking.
- **Fault-Tolerant Sync Ingestion & Reconciler:** FastAPI (`asyncpg`) commits documents and `PENDING` jobs atomically before Celery (`psycopg`, sync `boto3`, sync embedder) processes them. A Celery Beat reconciler recovers stale `PENDING`/`QUEUED`/`FAILED` jobs, fails dead-heartbeat `PROCESSING` jobs, retries missed cache invalidations, and routes exhausted/permanent failures to `dead_letter_jobs` with API replay.
- **Redis Version-Keyed Cache-Aside & Atomic Lua Rate Limiter:** O(1) cache invalidation via `INCR rag:{tenant}:ver` on ingestion completion (no `SCAN` races) and an atomic server-time `token_bucket.lua` script enforcing per-tenant endpoint costs (`chat=5`, `upload=3`, `search=1`).
- **Two-Tier Evals & Observability:** 70-query machine-validated golden dataset (`evals/golden_dataset.jsonl`), calibrated Tier-1 deterministic PR gate (`pytest -m tier1_eval`), Tier-2 live LLM-as-a-judge harness, structured JSON `request_summary` logs, and optional Langfuse v4/SDK v5 tracing.
- **Load Testing, CI & AWS Readiness:** 200k-chunk Locust benchmark suite (S0/S1/S2, rate-limit probe, live SSE TTFT), 3-job GitHub Actions CI (`lint-typecheck`, `tests`, `docker-build`) + nightly Tier-2 evals, and an EC2 + RDS + ElastiCache + S3 production compose & preflight suite.

## System Architecture

```mermaid
flowchart LR
    Client["Client: curl, SSE CLI, Locust"] --> API["FastAPI (asyncpg)"]
    subgraph API_Layer["FastAPI Process"]
        MW["ASGI Middleware: request_id, JWT/API-Key, AuthContext"]
        RL["Lua Token-Bucket Rate Limiter"]
        Routers["Routers: documents, jobs, chat (SSE), retrieval"]
        AG["LangGraph Agent + AsyncPostgresSaver"]
        RS["RetrievalService + ChunkRepository"]
    end
    API --> MW --> RL --> Routers
    Routers --> AG --> RS
    Routers --> RS
    RS -->|"cache-aside + ver key"| REDIS_C["Redis db1: Cache & Rate Limit"]
    RL --> REDIS_C
    RS -->|"SQL ACL + HNSW + FTS RRF"| PG["PostgreSQL 16 + pgvector"]
    AG -->|"checkpoints"| PG
    Routers -->|"presigned/stream"| S3["S3 / MinIO"]
    Routers -->|"apply_async after commit"| REDIS_B["Redis db0: Celery Broker"]
    REDIS_B --> WORKER["Celery Worker (sync psycopg + boto3)"]
    BEAT["Celery Beat Reconciler"] --> PG
    BEAT --> REDIS_B
    WORKER --> S3
    WORKER --> PG
    WORKER -->|"INCR rag:tenant:ver"| REDIS_C
    AG --> LLM["LLM: OpenAI-compat or Mock"]
    RS --> EMB["Embedder: bge-small / OpenAI / Mock"]
    RS --> RR["Reranker: MiniLM / Cohere / Mock"]
    API_Layer --> OBS["Structlog JSON + Langfuse"]
    WORKER --> OBS
```

See [`docs/architecture.md`](docs/architecture.md) for sequence diagrams, the ingestion state machine, LangGraph HITL flow, and all 5 ADRs.

## Quickstart

Prerequisites: Docker with Compose v2, Python 3.12, and `curl`. `make` is optional (on Windows without `make`, use the direct commands shown alongside each target).

```bash
# 1. Configure environment (set JWT_SECRET and API_KEY_HMAC_SECRET >= 32 chars for non-dev use)
cp .env.example .env

# 2. Start the full stack: postgres (pgvector), redis, minio, minio-init, migrate, api, worker, beat
make up                      # Direct: docker compose up -d --build
docker compose ps            # migrate exits 0; api becomes healthy
curl http://localhost:8000/healthz
curl http://localhost:8000/readyz
```

### Seed Demo Corpus & Chat (Mock or Live LLM)

```bash
# Provision acme_corp & globex_inc, ingest data/demo/ PDFs, and run the guided walkthrough
make seed                    # Windows: .venv\Scripts\python.exe scripts\seed_demo.py --mode mock
```

Use `--mode live` with an `openai_compat` LLM configured in `.env`, `--fast` to skip pauses, or `--reset` to rotate `.demo_keys.json`.

```bash
# Interactive SSE chat and HITL ticket approval
TOKEN=$(python scripts/issue_token.py --tenant acme_corp --sub alice --roles employee --ttl-minutes 30)
python scripts/chat_cli.py --token "$TOKEN" "What does POL-SEC-014 require for passwords?"

# Trigger HITL interrupt() for a compliance ticket
python scripts/chat_cli.py --token "$TOKEN" "Please open a compliance ticket: contractors have no password policy"

# Approve from a separate legal/hr_admin user (self-approval is blocked by default)
LEGAL=$(python scripts/issue_token.py --tenant acme_corp --sub bob --roles legal --ttl-minutes 30)
python scripts/chat_cli.py --token "$LEGAL" approve <thread_id> --decision approve
```

### Host Development & Smoke Test

To run `api`, `worker`, or `beat` directly on your host against Dockerized Postgres/Redis/MinIO:

```bash
make infra                   # docker compose up -d postgres redis minio minio-init
python -m venv .venv         # Python 3.12
make install                 # CPU-only torch first, then pip install -e ".[dev]"
make migrate                 # alembic upgrade head
make dev-api                 # Terminal 1: uvicorn app.main:app --reload --port 8000
make dev-worker              # Terminal 2: celery -A app.worker.celery_app worker -Q ingestion -c 1 --loglevel=INFO
make dev-beat                # Terminal 3: celery -A app.worker.celery_app beat --loglevel=INFO
make smoke                   # bash scripts/smoke_phase1.sh
```

## Provider Configuration

| Component | Env Variable | Default | Options & Notes |
|---|---|---|---|
| **LLM** | `LLM_PROVIDER` | `mock` | `mock` (CI/load tests) or `openai_compat` (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `JUDGE_MODEL`). |
| **Embeddings** | `EMBEDDING_PROVIDER` | `local` | `local` (`BAAI/bge-small-en-v1.5`, `EMBEDDING_DIM=384`), `openai` (`text-embedding-3-small`, `EMBEDDING_DIM=1536`), `mock` (unit/load tests). |
| **Reranker** | `RERANKER_PROVIDER` | `cross_encoder` | `cross_encoder` (`cross-encoder/ms-marco-MiniLM-L-6-v2`), `cohere` (`COHERE_API_KEY`), `none`, `mock`. |
| **Torch** | `requirements/torch-cpu.txt` | CPU-only | Keep `torch` out of `pyproject.toml`; install CPU wheels before `pip install -e ".[dev]"`. |

> **`EMBEDDING_DIM` Rule:** `chunks.embedding vector(N)` is created at migration time from `EMBEDDING_DIM`. Both the API and Celery worker fail fast on startup if the active embedder's dimension does not match the database column. To switch models or dimensions on an existing database, run `python scripts/reembed.py --dry-run` first, then execute `scripts/reembed.py` to backfill and rebuild the HNSW index.

## Benchmarks Snapshot

All Part A numbers below are measured directly from committed/generated artifacts (`evals/reports/tier1-latest.json` and `evals/reports/load/s{0,1,2}_stats.csv`). See [`docs/benchmarks.md`](docs/benchmarks.md) for methodology, `EXPLAIN (ANALYZE, BUFFERS)` plans, and reproduction commands.

### Tier-1 Retrieval (40 Answerable Golden Queries, Real `bge-small-en-v1.5` + `MiniLM-L-6-v2`)

| Mode | Overall Recall@5 | Overall MRR | `exact_id` Recall@5 |
|---|---|---|---|
| `vector_only` | 0.9125 | 0.8883 | 0.8750 |
| `hybrid` | 0.9375 | 0.9042 | 0.8750 |
| `hybrid_rerank` | 0.9875 | 0.9542 | 1.0000 |

- Calibrated refusal threshold: `REFUSAL_MIN_RERANK_SCORE=4.26` (`evals/thresholds.json`).

### Locust Load Tests (200k Synthetic Chunks, 50 Concurrent Users, Mock Providers)

| Scenario | RPS | Failures % | P50 ms | P95 ms | P99 ms | Cache Hit % |
|---|---|---|---|---|---|---|
| `s0` (no HNSW, no cache) | 67.15 | 0.00 | 470 | 1400 | 2200 | 0.0 |
| `s1` (HNSW, no cache) | 69.61 | 0.00 | 470 | 1300 | 1900 | 0.0 |
| `s2` (HNSW + Redis cache) | 136.46 | 0.00 | 22 | 470 | 950 | 85.7 |

### Live LLM Benchmarks (Part B — Pending Live API Run)

| Live SSE (`LOADTEST_MODE=live`, 10 users) | TTFT P50 | TTFT P95 | Total P95 | USD / query |
|---|---|---|---|---|
| `live_u10` | Pending live API run | Pending live API run | Pending live API run | Pending live API run |

| Tier-2 Agent Quality (`evals.runner tier2`) | Faithfulness | Citation validity | Citation correctness | Refusal accuracy |
|---|---|---|---|---|
| `vector_only` | Pending live API run | Pending live API run | Pending live API run | Pending live API run |
| `hybrid_rerank` | Pending live API run | Pending live API run | Pending live API run | Pending live API run |

## Testing & CI

```bash
make lint                    # ruff check . && ruff format --check .
make typecheck               # mypy app evals
make test-unit               # pytest -m unit -q
make test-int                # pytest -m "integration and not slow" -q (requires `make infra`)
pytest -m slow -q            # real embedder + cross-encoder end-to-end API tests
make eval-t1                 # pytest -m tier1_eval -q (Tier-1 PR gate)
python -m evals.runner tier2 --modes vector_only,hybrid_rerank --llm live --label before-after
```

GitHub Actions (`.github/workflows/ci.yml`) enforces three required branch-protection checks:
- `lint-typecheck` — `ruff`, `mypy app evals`, `evals.validate_golden`, `generate_corpus.py --check`, `actionlint`
- `tests` — unit, integration (`not slow`), and `tier1_eval` against Postgres/Redis/MinIO with CPU-only `torch` and cached HuggingFace weights
- `docker-build` — builds the production image and verifies no CUDA `torch` packages are present

`.github/workflows/nightly-evals.yml` runs the live Tier-2 benchmark daily (or via `workflow_dispatch`) and checks for regressions against `evals/reports/baseline.json` when present.

## Documentation Map

- [`docs/architecture.md`](docs/architecture.md) — System topology, ingestion state machine, retrieval & LangGraph HITL diagrams, all 5 ADRs, and failure-mode handling.
- [`docs/benchmarks.md`](docs/benchmarks.md) — Tier-1 retrieval & calibration, Locust S0/S1/S2 results, `EXPLAIN (ANALYZE, BUFFERS)` evidence, and live benchmark reproduction.
- [`docs/aws-deployment.md`](docs/aws-deployment.md) — EC2 + RDS PostgreSQL 16 + ElastiCache Redis + S3 deployment checklist, `aws_preflight.py`, and smoke test.
- [`loadtests/README.md`](loadtests/README.md) — Step-by-step guide for 200k-chunk synthetic loading, S0/S1/S2 runs, rate-limit probe, and live TTFT.
- [`evals/README.md`](evals/README.md) — Golden dataset schema, composition, authoring rules, and validation.

## Licensing Note & Non-Goals

- **Licensing:** `pymupdf` (PDF parsing) is licensed under **AGPL-3.0** (commercial license available). It sits behind a minimal `Parser` protocol in `app/ingestion/parsers/` so it can be swapped (e.g., for `pypdf`) without touching the ingestion pipeline.
- **Explicit Non-Goals (v1):** OCR for scanned PDFs, live document `PATCH` for `allowed_roles` mutation (roles are immutable per uploaded document in v1), multi-region active-active replication, and Kubernetes/Terraform manifests (deployment targets single-host Docker Compose on EC2 with managed RDS/ElastiCache/S3).
