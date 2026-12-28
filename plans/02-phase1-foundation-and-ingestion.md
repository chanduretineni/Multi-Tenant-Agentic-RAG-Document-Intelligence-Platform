# 02 — Phase 1: Foundation and Fault-Tolerant Ingestion

Prerequisite reading: [`01-architecture-and-schema.md`](01-architecture-and-schema.md) (sections referenced as `01 §N`).

**Phase goal:** a running stack (Postgres+pgvector, Redis, MinIO, FastAPI, Celery worker, Celery Beat) with JWT/API-key auth, idempotent upload, sync Celery ingestion that writes embedded chunks, a stale-job reconciler, a persistent DLQ with replay, and tests proving each reliability property.

**Rules for every task below:** one task at a time; run that task's checks before the next; update its `Status` line when done; add any context the next task needs to the "Handoff notes" section at the bottom of this file.

---

## P1-T01 — Repo scaffolding and tooling

- **Intent:** a reproducible Python 3.12 project with lint, type-check and test commands, so every later task has a green baseline.
- **Expected outcomes:** `make lint`, `make typecheck`, `make test-unit` run (with zero tests initially passing a smoke test); `.env.example` documents every variable from `01 §3`.
- **Todo:**
  1. Create `pyproject.toml` (project `rag-platform`, `requires-python = ">=3.12,<3.13"`). Runtime deps: `fastapi`, `uvicorn[standard]`, `pydantic>=2`, `pydantic-settings`, `sqlalchemy[asyncio]>=2.0`, `asyncpg`, `psycopg[binary,pool]>=3`, `alembic`, `pgvector`, `celery[redis]`, `redis`, `boto3`, `pymupdf`, `openai`, `httpx`, `sentence-transformers`, `langgraph`, `langgraph-checkpoint-postgres`, `pyjwt`, `structlog`, `langfuse`, `python-multipart`, `tenacity`. Extras: `cohere` (optional extra `cohere`), `dev` (`pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `mypy`, `reportlab`, `locust`, `types-boto3`, `fakeredis` not used — integration tests use real Redis). **Pin exact versions** at implementation time (resolve once, record in `pyproject.toml`).
  2. `torch` is **not** in `pyproject.toml`; create `requirements/torch-cpu.txt` with an exact pinned `torch==<ver>+cpu` line installed with `pip install --index-url https://download.pytorch.org/whl/cpu -r requirements/torch-cpu.txt` **before** `pip install -e ".[dev]"` (used by Dockerfile, CI and `make install`).
  3. Configure `[tool.ruff]` (line length 100, rules `E,F,I,UP,B,ASYNC,S` with `S101` ignored in tests), `[tool.mypy]` (strict for `app/`), `[tool.pytest.ini_options]` (`asyncio_mode = "auto"`, markers `unit`, `integration`, `tier1_eval`, `slow`, `testpaths = ["tests"]`).
  4. Create `Makefile` targets: `install`, `lint`, `typecheck`, `test-unit`, `test-int`, `test-all`, `up`, `down`, `migrate`, `logs`, `seed`, `eval-t1`, `eval-t2`, `loadtest-mock`, `loadtest-live`.
  5. Create `.gitignore` (venv, `__pycache__`, `.env`, `evals/reports/*` except `.gitkeep`, `.hf_cache`), `.env.example`, and empty package skeletons from `01 §2` (`app/**/__init__.py`).
  6. Add `tests/unit/test_smoke.py` (imports `app`).
  7. Create `tests/fixtures/` and `scripts/make_fixtures.py` (reportlab with `rl_config.invariant = 1` for deterministic bytes): `sample_policy.pdf` (3 pages, headings, contains `POL-SEC-014` and `POL-SEC-019` on different pages), `other.pdf` (1 page, distinct content so its SHA-256 differs), `corrupt.pdf` (truncated bytes starting with `%PDF-`), `image_only.pdf` (no text layer), `sample_policy.md`. Commit the generated files (same "committed, never regenerated in CI" rule as the demo corpus). Tasks T07–T11 and their verification commands rely on these.
- **Relevant context:** `01 §2` directory tree, `01 §3` env table.
- **Verify:** `make install && make lint && make typecheck && make test-unit`.
- **Status:** `[ ] pending`

## P1-T02 — Settings and structured logging

- **Intent:** one validated config object and JSON logs with `request_id`/`tenant_id` correlation from the first line of code.
- **Expected outcomes:** app refuses to start with missing/short secrets; every log line is JSON and carries bound context vars.
- **Todo:**
  1. `app/config.py`: `Settings(BaseSettings)` exposing every variable in `01 §3` with types, defaults and validators (secrets >= 32 chars; `EMBEDDING_DIM` in `{384, 768, 1024, 1536}` and <= 2000; comma-separated role lists parsed into `frozenset[str]`; `LLM_PROVIDER`, `EMBEDDING_PROVIDER`, `RERANKER_PROVIDER` as `Literal`). `get_settings()` with `functools.lru_cache`.
  2. `app/logging_config.py`: `configure_logging(settings)` using `structlog` with `merge_contextvars`, `add_log_level`, `TimeStamper(fmt="iso")`, `JSONRenderer`; stdlib logging routed through structlog; helper `bind_request_context(request_id, tenant_id, sub)`.
  3. `app/core/errors.py`: `AppError(code, http_status, message)` plus subclasses `Unauthenticated`, `Forbidden`, `NotFound`, `Conflict`, `PayloadTooLarge`, `UnsupportedMedia`, `RateLimited(retry_after_s)`, `UpstreamUnavailable`; exception handlers registered in `create_app()` producing the `01 §6` error envelope.
  4. Unit tests: `tests/unit/test_config.py` (short secret rejected, role parsing), `tests/unit/test_logging.py` (bound `tenant_id` appears in JSON output).
- **Relevant context:** `01 §3`, error envelope in `01 §6`.
- **Verify:** `pytest tests/unit/test_config.py tests/unit/test_logging.py -q`.
- **Status:** `[ ] pending`

## P1-T03 — Docker Compose, Dockerfile, MinIO bucket init

- **Intent:** one command brings up all infra and the three app processes with health checks.
- **Expected outcomes:** `docker compose up -d` yields healthy `postgres`, `redis`, `minio`; `migrate` exits 0; `api` answers `/healthz`; `worker` and `beat` run.
- **Todo:**
  1. `Dockerfile` (multi-stage, `python:3.12-slim`): builder installs `requirements/torch-cpu.txt` with `--index-url https://download.pytorch.org/whl/cpu`, then `pip install .`; runtime stage copies site-packages, creates non-root user, sets `HF_HOME=/opt/hf`, and runs `python scripts/download_models.py` (add this script: downloads `BAAI/bge-small-en-v1.5` and `cross-encoder/ms-marco-MiniLM-L-6-v2` via `sentence_transformers`) so the image runs offline. Default `CMD` is uvicorn; worker/beat override `command` in compose.
  2. `docker-compose.yml` services: `postgres` (`image: ${PGVECTOR_IMAGE:-pgvector/pgvector:pg16}`, healthcheck `pg_isready`, volume, `shm_size: 256mb`), `redis` (`redis:7-alpine`, healthcheck `redis-cli ping`), `minio` (+ healthcheck), `minio-init` (`minio/mc`, creates `${S3_BUCKET}` idempotently), `migrate` (runs `alembic upgrade head` then `python scripts/init_checkpointer.py` — checkpointer script is added in phase 2; for now only alembic), `api` (`depends_on` migrate completed), `worker` (`celery -A app.worker.celery_app worker -Q ingestion -c 2 --loglevel=INFO`), `beat` (`celery -A app.worker.celery_app beat`). All app services use `env_file: .env`. Publish ports for host-run tests and tools: Postgres `5433:5432`, Redis `6380:6379`, MinIO `9000:9000` and console `9001:9001`, API `8000:8000`; `.env.example` provides a second set of host-side URLs (`localhost:5433`, `localhost:6380`, `localhost:9000`) used when running `pytest`/scripts outside containers, selected by `APP_ENV=local` vs container env.
  3. Document in `README.md` stub: `cp .env.example .env && make up`.
- **Relevant context:** `01 §1` architecture, `01 §3` env, torch CPU guardrail.
- **Verify:** `docker compose config -q && docker compose up -d --build && docker compose ps` (all `healthy`/`running`); `docker compose exec postgres psql -U rag -d rag -c "SELECT extversion FROM pg_extension WHERE extname='vector';"` after P1-T04 shows `>= 0.8.0`.
- **Status:** `[ ] pending`

## P1-T04 — Database layer and Alembic migrations

- **Intent:** exact schema from `01 §4` with two engine factories (async for API, sync for Celery) that cannot be mixed up.
- **Expected outcomes:** `alembic upgrade head` on an empty DB creates all Phase-1 tables and indexes; `alembic downgrade base` is clean; vector column dimension equals `EMBEDDING_DIM`.
- **Todo:**
  1. `app/db/base.py`: `Base(DeclarativeBase)` with naming convention for constraints/indexes.
  2. `app/db/models.py`: ORM models `Tenant`, `ApiKey`, `Document`, `IngestionJob`, `DeadLetterJob`, `Chunk` mirroring `01 §4` (use `pgvector.sqlalchemy.Vector(settings.EMBEDDING_DIM)`; `Chunk.content_tsv` declared as `Computed` / `TSVECTOR` read-only). Phase-2 models (`ChatThread`, `ComplianceTicket`) are added in P2-T01.
  3. `app/db/session_async.py`: `create_async_engine(DATABASE_URL_ASYNC, pool_size=10, max_overflow=10, pool_pre_ping=True)`, `async_sessionmaker(expire_on_commit=False)`, FastAPI dependency `get_session`.
  4. `app/db/session_sync.py`: `create_engine(DATABASE_URL_SYNC, pool_pre_ping=True)` with a `connect` event calling `pgvector.psycopg.register_vector`; `session_scope()` context manager (commit/rollback).
  5. `alembic.ini`, `migrations/env.py` (sync URL from `Settings`, `target_metadata=Base.metadata`); revisions `0001_extensions_and_core_tables` (`CREATE EXTENSION IF NOT EXISTS vector`; `tenants`, `api_keys`, `documents`), `0002_chunks_and_indexes` (`chunks` with `vector(EMBEDDING_DIM)`, HNSW cosine index `m=16, ef_construction=64`, GIN on `content_tsv`, btree on `tenant_id`; indexes created with raw `op.execute` because `postgresql_using` options for HNSW), `0003_jobs_dlq` (`ingestion_jobs`, `dead_letter_jobs`, partial indexes).
  6. `tests/integration/conftest.py`: session-scoped fixture that creates a throwaway database, runs `alembic upgrade head` against it, yields sync and async engines; per-test cleanup via `TRUNCATE ... RESTART IDENTITY CASCADE`.
  7. Tests: `tests/integration/test_schema.py` asserting (a) unique `(tenant_id, sha256)` raises on duplicate insert, (b) `uq_documents_tenant_slug`, (c) `chunks.embedding` `atttypmod == EMBEDDING_DIM`, (d) HNSW and GIN indexes exist in `pg_indexes`, (e) `ck_chunks_pages` rejects `page_end < page_start`, (f) job `status` CHECK rejects unknown values.
- **Relevant context:** `01 §4.1`, `§4.2`.
- **Verify:** `docker compose up -d postgres && alembic upgrade head && pytest tests/integration/test_schema.py -q`; `psql -c "\d chunks"`.
- **Status:** `[ ] pending`

## P1-T05 — Auth: AuthContext ContextVar, JWT, API keys, middleware

- **Intent:** a single, fail-closed identity path feeding a request-scoped ContextVar used by every later security decision.
- **Expected outcomes:** requests without valid credentials get `401`; `GET /api/v1/whoami` (temporary debug route, removed or kept behind `APP_ENV != prod`) returns the resolved context; JWT and API key produce identical `AuthContext`.
- **Todo:**
  1. `app/core/context.py`: `AuthContext` (frozen dataclass), `auth_ctx` ContextVar, `get_auth_context()`, `set_auth_context()` returning reset token.
  2. `app/auth/jwt_auth.py`: `verify_jwt(token, settings) -> AuthContext` per `01 §7` (HS256 pinned, required claims, issuer check, roles pattern validation).
  3. `app/auth/api_keys.py`: `generate_api_key(tenant_id, sub, roles, ttl)` → returns plaintext once + row values (`key_prefix`, `key_hash` = `HMAC_SHA256(API_KEY_HMAC_SECRET, full_key)`); `async resolve_api_key(session, raw_key) -> AuthContext` (prefix lookup, `hmac.compare_digest`, revoked/expired checks, dummy-compare on unknown prefix).
  4. `app/auth/middleware.py`: `RequestIdMiddleware` and `AuthContextMiddleware` as pure ASGI classes (see `01 §7`); public path allow-list `/healthz`, `/readyz`, `/docs`, `/openapi.json`; exactly-one-credential rule; binds `tenant_id`/`sub` into structlog contextvars; resets ContextVar in `finally`.
  5. `app/auth/deps.py`: `require_auth()` (returns `AuthContext`), `require_roles(*allowed)` dependency raising `Forbidden`.
  6. `scripts/issue_token.py` (`--tenant acme_corp --sub alice --roles employee,legal --ttl-minutes 60`, prints a JWT) and `scripts/create_api_key.py` (inserts into `api_keys`, prints the plaintext key once).
  7. Tests: `tests/unit/test_jwt_auth.py` (expired → rejected; missing `exp` → rejected; wrong secret; `alg=none`; wrong issuer; empty roles), `tests/unit/test_api_key_hash.py` (HMAC determinism, wrong key rejected), `tests/integration/test_auth_middleware.py` (no creds → 401; both creds → 401; revoked key → 401; expired key → 401; JWT and key yield equal `AuthContext`; ContextVar is reset after the request; streaming response still sees the context).
- **Relevant context:** `01 §7`; rules: HMAC not bcrypt, `compare_digest`, strict `exp`, fail closed.
- **Verify:** `pytest tests/unit/test_jwt_auth.py tests/unit/test_api_key_hash.py tests/integration/test_auth_middleware.py -q`; manual: `curl -i localhost:8000/api/v1/whoami` → 401; with `$(python scripts/issue_token.py ...)` → 200 with tenant/roles.
- **Status:** `[ ] pending`

## P1-T06 — Embedding provider interface and fail-fast dimension check

- **Intent:** swappable embedders (local bge default, OpenAI-compatible, mock) with a startup guard that prevents mixed-dimension corruption.
- **Expected outcomes:** API and worker both fail at startup (non-zero exit, clear log) when embedder dim != DB column dim, pgvector < 0.8.0, or (strict mode) stored `embedding_model` differs from the active model.
- **Todo:**
  1. `app/providers/embeddings/base.py`: `class Embedder(Protocol)` with `model_name: str`, `dim: int`, `embed_documents(texts: list[str]) -> list[list[float]]` (sync, batched), `embed_query(text: str) -> list[float]` (sync), and `async aembed_query(text)` implemented in a shared `AsyncEmbedderMixin` via `asyncio.to_thread`.
  2. `local_st.py`: `LocalSentenceTransformerEmbedder` (lazy model load, `normalize_embeddings=True`, `batch_size=EMBED_BATCH_SIZE`, applies `EMBEDDING_QUERY_PREFIX` to queries only, thread-safe single model instance, `device="cpu"`).
  3. `openai_compat.py`: `OpenAICompatEmbedder` using sync `openai.OpenAI(base_url, api_key)` and `embeddings.create(model, input=batch, dimensions=EMBEDDING_DIM when model supports it)`; maps `RateLimitError`/`APIConnectionError`/5xx to `TransientProviderError` and 4xx to `PermanentProviderError` (classes in `app/providers/errors.py`).
  4. `mock.py`: `MockEmbedder` — deterministic hash-seeded unit vectors of size `EMBEDDING_DIM` (stable across processes; for unit tests and load tests only).
  5. `app/providers/factory.py`: `build_embedder(settings)`.
  6. `app/providers/startup_checks.py`: `verify_pgvector_version(conn)` (`extversion >= 0.8.0` else `StartupCheckError`), `verify_embedding_dim(embedder, conn)` (read `atttypmod` of `chunks.embedding` via `pg_attribute`; embed a probe string; compare `len(vec)`, `embedder.dim`, `Settings.EMBEDDING_DIM`, DB dim — all four must match), `verify_embedding_model_consistency(conn, embedder, strict)` (`SELECT DISTINCT embedding_model FROM chunks`). Provide sync variants (worker/scripts) and async variants (API lifespan) sharing one pure comparison function.
  7. Wire: API `lifespan` in `app/main.py` runs the async checks; Celery `worker_ready`/`worker_process_init` signal in `app/worker/celery_app.py` runs the sync checks and calls `sys.exit(1)` on failure.
  8. Tests: `tests/unit/test_embedder_mock.py` (determinism, dim, unit norm), `tests/unit/test_dim_check_logic.py` (mismatch matrix), `tests/integration/test_startup_checks.py` (migrate with dim 384, run check with a `MockEmbedder(dim=1536)` → `StartupCheckError`; matching dim passes; insert chunk with model A then strict check with model B → fails).
- **Relevant context:** `01 §0` dimension policy, `01 §3` embed vars.
- **Verify:** `pytest tests/unit/test_embedder_mock.py tests/unit/test_dim_check_logic.py tests/integration/test_startup_checks.py -q`; manual negative test: `docker compose run --rm -e EMBEDDING_DIM=1536 api python -m app.providers.startup_checks` (and `EMBEDDING_DIM=1536 docker compose up api`) → exits non-zero with `StartupCheckError: embedding dimension mismatch (embedder=384, db=...)`.
- **Status:** `[ ] pending`

## P1-T07 — S3 storage and idempotent upload endpoint

- **Intent:** `POST /api/v1/documents` stores the raw file, creates `Document` + `IngestionJob(PENDING)` atomically, enqueues after commit, and returns `202`; duplicates are no-ops.
- **Expected outcomes:** uploading the same bytes twice (same tenant) yields one document/one job and a `200 duplicate:true`; same bytes in another tenant yields a separate document; failure to enqueue leaves the job `PENDING` (not lost).
- **Todo:**
  1. `app/storage/s3.py`: `S3Storage` wrapping sync `boto3.client("s3", endpoint_url=..., config=Config(retries={"max_attempts": 3, "mode": "standard"}))` with `put_fileobj(key, fileobj, content_type)`, `get_bytes(key)`, `head_bucket()`. Key format `{tenant_id}/{sha256}/{filename}` (content-addressed; re-upload overwrites identical bytes).
  2. `app/core/hashing.py`: `sha256_stream(fileobj, max_bytes)` (chunked read, raises `PayloadTooLarge` past `MAX_UPLOAD_MB`), `roles_hash`, `normalize_query`.
  3. `app/ingestion/upload_service.py`: `async handle_upload(session, storage, ctx, upload_file, allowed_roles, title, request_id)`:
     - validate role in `UPLOAD_ROLES`; `allowed_roles` non-empty and each matches `^[a-z_]{2,32}$`; content-type by magic bytes (`%PDF-` header, or UTF-8 decodable `.md`) → `UnsupportedMedia`;
     - spool to `SpooledTemporaryFile`, compute SHA-256 and size in one pass;
     - fast-path `SELECT` for existing `(tenant_id, sha256)` → return duplicate;
     - `await anyio.to_thread.run_sync(storage.put_fileobj, ...)` (boto3 is blocking);
     - one transaction: `INSERT INTO documents ... ON CONFLICT (tenant_id, sha256) DO NOTHING RETURNING id`; if no row returned → re-select winner and return duplicate; else insert `ingestion_jobs(status='PENDING', request_id=...)`; slug = slugified filename stem, on `(tenant_id, slug)` collision append `-{sha256[:8]}`;
     - after commit: `ingest_document.apply_async(args=[job_id], queue="ingestion", headers={"request_id": ...})` inside try/except; on success CAS `PENDING→QUEUED` (set `queued_at`, `celery_task_id`); on broker error log `enqueue_failed` and leave `PENDING` (reconciler recovers).
  4. `app/api/routers/documents.py`: `POST /documents` (rate-limit dependency is added in P2-T05), `GET /documents` (tenant + ACL filtered list: `WHERE tenant_id=:t AND allowed_roles && :roles`), `GET /documents/{id}` (same ACL; non-visible → `404`).
  5. `app/api/schemas.py`: `UploadResponse`, `DocumentOut`.
  6. Tests: `tests/integration/test_upload.py` — uses MinIO from compose; asserts: PDF accepted with `202` and rows created; duplicate returns `200 duplicate:true` with same ids and **no second job**; concurrent duplicate uploads (`asyncio.gather` of 10) create exactly one document; same file in another tenant → distinct doc; oversize → `413`; non-PDF bytes with `.pdf` name → `415`; `employee` role (not in `UPLOAD_ROLES`) → `403`; broker down (patch `apply_async` to raise) → still `202`, job stays `PENDING`; object exists in MinIO at the expected key.
- **Relevant context:** `01 §6.1`, `01 §4.4`, ADR-4.
- **Verify:** `pytest tests/integration/test_upload.py -q`; manual: `curl -s -X POST localhost:8000/api/v1/documents -H "Authorization: Bearer $T" -F file=@tests/fixtures/sample_policy.md -F allowed_roles=employee,legal` twice (second → `duplicate:true`).
- **Status:** `[ ] pending`

## P1-T08 — Parsers, chunker and ID-token handling

- **Intent:** turn PDFs/Markdown into section-aware, page-attributed chunks that preserve citation metadata and keep exact IDs searchable.
- **Expected outcomes:** `parse(bytes) -> ParsedDocument(pages=[PageBlocks])` and `chunk(parsed) -> list[ChunkDraft]` where each draft has `page_start/page_end/section_path/content`; chunks never cross section boundaries; policy IDs survive tokenization.
- **Todo:**
  1. `app/ingestion/parsers/pdf_parser.py`: `PdfParser.parse(data: bytes)` using `pymupdf.open(stream=data, filetype="pdf")`; per page `page.get_text("dict")` → lines with font size/bold flags; heading heuristic = line max span size >= 1.15 × page body median size or bold with len <= 120 chars and no terminal period; maintain heading stack to produce `section_path` like `"4. Access Control > 4.2 Passwords"`; emits `Block(page_no (1-based), section_path, text)`. Raises `CorruptDocument` on open failure, `NoExtractableText` when total text < 50 chars (scanned PDF; OCR is out of scope), both **permanent** errors. Define `Parser` Protocol so `pypdf` could be dropped in.
  2. `app/ingestion/parsers/markdown_parser.py`: ATX headings (`#`..`######`) build `section_path`; all blocks `page_no=1`; strips front matter; decode UTF-8 (permanent error otherwise).
  3. `app/ingestion/chunker.py`: `chunk_blocks(blocks, target=CHUNK_TARGET_CHARS, max_=CHUNK_MAX_CHARS, overlap=CHUNK_OVERLAP_CHARS)`: group consecutive blocks **within the same `section_path`**, accumulate to `target`; split oversize text by recursive separators `["\n\n", "\n", ". ", " "]` with overlap; record `page_start/page_end` as min/max block page; `chunk_index` sequential per document; also returns `embedding_input = f"{doc_title} > {section_path}\n{content}"` (stored `content` stays raw).
  4. `app/ingestion/id_tokens.py`: `extract_ids(text)` regex for policy-style IDs (`[A-Z]{2,6}(?:-[A-Z0-9]{2,6}){1,3}-\d{2,4}` and common acronyms list); used only if the FTS tokenization test below fails (see `01 §4.2`).
  5. Tests: `tests/unit/test_chunker.py` (no chunk crosses section; overlap present; page range correct; max size honored; deterministic), `tests/unit/test_pdf_parser.py` using a tiny PDF generated in the test with `reportlab` (headings detected; page numbers 1-based; corrupt bytes → `CorruptDocument`; image-only PDF → `NoExtractableText`), `tests/unit/test_markdown_parser.py`, `tests/integration/test_fts_id_tokens.py` (insert two chunks containing `POL-SEC-014` and `POL-SEC-019`; `to_tsquery('english','POL-SEC-014')` matches only the first; if it does not, implement the `id_tokens` normalization path and make the test pass).
- **Relevant context:** `01 §4.2` notes on ID tokenization; chunk columns in `01 §4.2`.
- **Verify:** `pytest tests/unit/test_chunker.py tests/unit/test_pdf_parser.py tests/unit/test_markdown_parser.py tests/integration/test_fts_id_tokens.py -q`.
- **Status:** `[ ] pending`

## P1-T09 — Sync Celery app, ingestion pipeline, retries and DLQ

- **Intent:** a worker that processes jobs with at-least-once delivery, idempotent effects, bounded retries with exponential backoff + jitter, and persistent DLQ on poison/exhaustion — with **no `asyncio.run()`**.
- **Expected outcomes:** a valid PDF reaches `COMPLETED` with chunks; a corrupt PDF goes straight to `DLQ`; a transiently failing embedder retries with growing delays then `DLQ`; duplicate task delivery processes once.
- **Todo:**
  1. `app/worker/celery_app.py`: `Celery("rag", broker=REDIS_BROKER_URL)`; config `task_acks_late=True`, `task_reject_on_worker_lost=True`, `worker_prefetch_multiplier=1`, `task_default_queue="ingestion"`, `broker_transport_options={"visibility_timeout": 3600}`, `task_serializer="json"`, `task_time_limit=900`, `task_soft_time_limit=840`, `beat_schedule` (added in P1-T10); signal `worker_process_init` builds the sync engine, S3 client and embedder (post-fork, so torch/threads are fork-safe) and runs `app/providers/startup_checks` (sync); `task_prerun` binds `job_id`, `tenant_id`, `request_id` into structlog.
  2. `app/ingestion/errors.py`: `TransientIngestionError`, `PermanentIngestionError`, `CorruptDocument`, `NoExtractableText`, `UnsupportedFileType`; mapping from `botocore.ClientError` (5xx/throttling → transient, `NoSuchKey` → permanent), `sqlalchemy.exc.OperationalError` (transient), `TransientProviderError` (transient), `PermanentProviderError` (permanent).
  3. `app/worker/job_state.py`: `transition(session, job_id, from_states, to_state, **fields) -> bool` (CAS UPDATE, sets `updated_at`), `claim_job(session, job_id)` (`QUEUED→PROCESSING`, sets `started_at`, `heartbeat_at`, `attempts = attempts + 1`; returns `None` if CAS lost), `heartbeat(session, job_id)`.
  4. `app/ingestion/pipeline.py`: `process_job(session_factory, storage, embedder, job_id)` in stages with a heartbeat after each: (1) fetch job+document, (2) `storage.get_bytes(s3_key)`, (3) parse, (4) chunk, (5) embed in batches of `EMBED_BATCH_SIZE` **outside** any DB transaction, (6) single short transaction: `DELETE FROM chunks WHERE document_id=:d`, bulk `INSERT` chunks (copying `tenant_id`, `allowed_roles`, `embedding_model=embedder.model_name`), `UPDATE documents SET page_count, embedding_model, ingested_at`, CAS job `PROCESSING→COMPLETED` (`completed_at`), (7) after commit, `INCR rag:{tenant}:ver` with a **sync** redis client (done in P2-T04; until then stub `invalidate_tenant_cache(tenant_id)` that logs) then stamp `cache_invalidated_at`.
  5. `app/worker/dlq.py`: `move_to_dlq(session, job, exc)` — one transaction: CAS `FAILED→DLQ`, insert `dead_letter_jobs` (`error_class`, `error_message`, `traceback`, `attempts`).
  6. `app/worker/tasks.py`: `@celery_app.task(bind=True, name="ingest_document", max_retries=INGEST_MAX_RETRIES)`; body: `claim_job` (no-op return if lost); `try: process_job(...)`; `except PermanentIngestionError`: CAS `PROCESSING→FAILED` then `move_to_dlq`; `except TransientIngestionError`: CAS `PROCESSING→FAILED` (store `last_error`); if `self.request.retries >= max_retries` → `move_to_dlq`; else CAS `FAILED→QUEUED` and `raise self.retry(exc=exc, countdown=min(MAX, BASE * 2**retries) * uniform(0.8, 1.2))`; unexpected `Exception` is treated as transient. Tasks accept only `job_id` and load everything from Postgres (small, replay-safe payload).
  7. `scripts/` none. Add `app/worker/__init__.py` import of tasks so `-A app.worker.celery_app` registers them.
  8. Tests (integration, real Postgres/MinIO/Redis; Celery in eager mode via `celery_app.conf.task_always_eager = True` for retry logic plus direct `process_job` calls): `tests/integration/test_ingestion_pipeline.py` (happy path: chunks have embeddings of correct dim, correct `tenant_id`/`allowed_roles`, pages, `embedding_model`; re-processing replaces chunks without duplicates), `tests/integration/test_ingestion_failures.py` (corrupt PDF → `DLQ` in one attempt with `dead_letter_jobs` row; embedder raising `TransientProviderError` N times → `attempts` increments, backoff countdowns recorded and strictly increasing (capture `retry` calls), final `DLQ` after `INGEST_MAX_RETRIES`; duplicate delivery: call task twice concurrently → exactly one `PROCESSING` claim, chunks count unchanged), `tests/unit/test_import_boundaries.py` (AST scan: `app/worker` and `app/ingestion` contain no `asyncio.run`, no `asyncpg`, no import of `app.db.session_async`).
- **Relevant context:** `01 §4.4` state machine, ADR-2, ADR-4.
- **Verify:** `pytest tests/integration/test_ingestion_pipeline.py tests/integration/test_ingestion_failures.py tests/unit/test_import_boundaries.py -q`; live: start stack, upload `data/demo/...pdf`, `watch curl -s localhost:8000/api/v1/jobs/$JOB` shows `QUEUED → PROCESSING → COMPLETED`; `docker compose logs worker | jq 'select(.job_id=="'$JOB'")'`.
- **Status:** `[ ] pending`

## P1-T10 — Beat stale-job reconciler, DLQ replay and job endpoints

- **Intent:** recover from lost enqueues and dead workers without manual intervention; make poisoned jobs replayable.
- **Expected outcomes:** killing Redis right after DB commit leaves a `PENDING` job that is enqueued within one reconciler cycle after Redis returns; `kill -9` of a worker mid-job results in the job being retried; a DLQ job can be replayed through the API.
- **Todo:**
  1. `app/worker/reconciler.py`: `reconcile_stale_jobs` Celery task, scheduled by Beat every `RECONCILER_INTERVAL_S`. Each sweep uses `SELECT ... FOR UPDATE SKIP LOCKED LIMIT 100` and compare-and-set updates:
     1. `PENDING` older than `PENDING_STALE_S` → enqueue → `QUEUED`;
     2. `QUEUED` with `queued_at` older than `QUEUED_STALE_S` → re-enqueue (increment `reconcile_count`);
     3. `PROCESSING` with `heartbeat_at` older than `PROCESSING_STALE_S` → CAS `PROCESSING→FAILED`, `last_error='heartbeat_timeout'`, then same retry/DLQ decision as the task (shared helper `decide_retry_or_dlq` in `app/worker/dlq.py`);
     4. `FAILED` with `updated_at` older than `FAILED_STALE_S` → treat as lost retry → re-enqueue or DLQ;
     5. `COMPLETED` with `cache_invalidated_at IS NULL` → `INCR` version key, stamp (stubbed until P2-T04).
     Returns a summary dict logged as `reconciler_sweep` (counts per sweep type).
  2. `beat_schedule` in `celery_app.py`: `{"reconcile-stale-jobs": {"task": "reconcile_stale_jobs", "schedule": RECONCILER_INTERVAL_S}}`.
  3. `app/api/routers/jobs.py`: `GET /jobs/{job_id}`; `POST /jobs/{job_id}/replay` — requires `UPLOAD_ROLES`; tenant-scoped (`404` otherwise); in one transaction CAS `DLQ→PENDING` (reset `attempts=0`, `last_error=NULL`), stamp the latest `dead_letter_jobs` row `replayed_at/replayed_by=ctx.sub`; then enqueue and CAS `PENDING→QUEUED`; non-DLQ → `409`.
  4. Tests: `tests/integration/test_reconciler.py` — (a) insert `PENDING` job with `created_at/updated_at` in the past, run `reconcile_stale_jobs()` directly with `apply_async` patched → job becomes `QUEUED` and enqueue called once; (b) fresh `PENDING` is untouched; (c) stale `PROCESSING` (old heartbeat) → `FAILED` then re-queued (attempts < max) or `DLQ` (attempts >= max); (d) two concurrent reconciler runs do not double-enqueue (SKIP LOCKED + CAS); (e) `COMPLETED` with null `cache_invalidated_at` handled. `tests/integration/test_replay.py` — DLQ job replayed by `legal` of same tenant → `202`, status progresses; other tenant → `404`; `employee` → `403`; non-DLQ → `409`; second replay while `PENDING/QUEUED` → `409`; replay of a corrupt file lands in DLQ again with a new `dead_letter_jobs` row.
- **Relevant context:** `01 §4.4`, ADR-4, `01 §6.2–6.3`.
- **Verify:** `pytest tests/integration/test_reconciler.py tests/integration/test_replay.py -q`; chaos check (manual): `docker compose stop redis`, upload (job stays `PENDING`), `docker compose start redis`, wait one interval, job reaches `COMPLETED`; `docker compose kill -s KILL worker` mid-ingest of a large file, `docker compose up -d worker`, job completes.
- **Status:** `[ ] pending`

## P1-T11 — Phase-1 hardening, health endpoints and verification gate

- **Intent:** finish operability pieces and prove the whole phase.
- **Expected outcomes:** `/healthz` and `/readyz` behave per `01 §6.6`; full test suite green; exit checklist signed off.
- **Todo:**
  1. `app/api/routers/health.py`: `/healthz` (always 200), `/readyz` (Postgres `SELECT 1`, Redis `PING`, `S3Storage.head_bucket()`, startup checks flag; `503` with failing component names otherwise).
  2. `app/main.py`: `create_app()` wiring middleware order (`RequestIdMiddleware` → `AuthContextMiddleware`), routers under `/api/v1`, exception handlers, lifespan (settings, logging, engines, embedder, startup checks, `app.state`).
  3. `Makefile`: `make test-all` runs unit then integration; `make smoke` runs the curl script `scripts/smoke_phase1.sh` (issue token → upload → poll job → list documents).
  4. Update `README.md` quickstart with real commands.
- **Relevant context:** all prior Phase-1 tasks.
- **Status:** `[ ] pending`

## P1-T12 — `scripts/reembed.py` (embedding model / dimension migration)

- **Intent:** make the "switch embedding model" path real and safe: re-embed all chunks into a new column, build the new index, then swap atomically — so changing `EMBEDDING_DIM` never corrupts retrieval.
- **Expected outcomes:** `python scripts/reembed.py --target-model text-embedding-3-small --target-dim 1536` converts a populated 384-dim database to 1536 dims with no query returning mixed-dimension data; the script is resumable and has a dry-run mode; after the swap the startup check passes only with the new env values.
- **Todo:**
  1. CLI flags: `--target-model`, `--target-dim`, `--provider` (`local|openai|mock`), `--batch-size` (default `EMBED_BATCH_SIZE`), `--dry-run`, `--yes`. Builds the target embedder with the same factory as the app and **verifies its real output dimension equals `--target-dim`** before touching the DB.
  2. Stage A (idempotent, resumable): `ALTER TABLE chunks ADD COLUMN IF NOT EXISTS embedding_new vector(:target_dim), ADD COLUMN IF NOT EXISTS embedding_model_new text`; keyset-paginate `WHERE embedding_new IS NULL ORDER BY id LIMIT :batch` joining `documents` to rebuild `embedding_input` (`title > section_path\ncontent`); embed in batches (sync, same code path as ingestion); `UPDATE` each batch in its own short transaction; progress logging; safe to kill and rerun.
  3. Stage B: `CREATE INDEX CONCURRENTLY ix_chunks_embedding_hnsw_new ON chunks USING hnsw (embedding_new vector_cosine_ops) WITH (m = 16, ef_construction = 64)`; verify `count(*) WHERE embedding_new IS NULL = 0`.
  4. Stage C (single transaction, `LOCK TABLE chunks IN ACCESS EXCLUSIVE MODE`): drop old index and `embedding`, rename `embedding_new → embedding` and the new index to `ix_chunks_embedding_hnsw`, set `NOT NULL`, set `embedding_model = embedding_model_new`, drop helper columns, update `documents.embedding_model`.
  5. Stage D: `INCR rag:{tenant}:ver` for every tenant (cache invalidation), print the exact env changes required (`EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_DIM`) and the restart command; the API/worker startup check refuses to boot with the old values.
  6. Resulting schema must be identical to what Alembic revision `0002` produces for the new dimension (asserted in tests by comparing `atttypmod` and the `pg_get_indexdef` output), so fresh installs and migrated installs converge.
  7. Tests: `tests/integration/test_reembed.py` — populate with `MockEmbedder(384)`, run script functions with `MockEmbedder(768)` as target: all chunks re-embedded, column dimension 768, retrieval works through `ChunkRepository`, startup check passes with new settings and fails with old; `--dry-run` changes nothing; simulated crash after N batches then rerun completes without re-embedding finished rows; index definition matches the canonical one.
- **Relevant context:** `01 §0` dimension policy, `01 §4.2`, P1-T06 startup checks.
- **Verify:** `pytest tests/integration/test_reembed.py -q`; manual: `python scripts/reembed.py --provider mock --target-model mock-768 --target-dim 768 --dry-run`.
- **Status:** `[ ] pending`



---

## Phase 1 Verification Gate (run in order; all must pass before Phase 2)

```bash
# 1. Static + unit
make lint && make typecheck && pytest -m unit -q

# 2. Infra up and migrated
cp .env.example .env     # set JWT_SECRET, API_KEY_HMAC_SECRET (>= 32 chars)
docker compose up -d --build
docker compose ps        # postgres, redis, minio healthy; migrate exited 0; api/worker/beat running
docker compose exec postgres psql -U rag -d rag -c "SELECT extversion FROM pg_extension WHERE extname='vector';"   # >= 0.8.0
docker compose exec postgres psql -U rag -d rag -c "\d chunks" | grep -E "embedding|content_tsv"
docker compose exec postgres psql -U rag -d rag -c "SELECT indexname FROM pg_indexes WHERE tablename='chunks';"    # hnsw, gin, tenant

# 3. Integration suite (real Postgres/Redis/MinIO)
pytest -m integration -q

# 4. Auth smoke
curl -s -o /dev/null -w "%{http_code}\n" localhost:8000/api/v1/documents                       # 401
export T=$(python scripts/issue_token.py --tenant acme_corp --sub alice --roles hr_admin --ttl-minutes 30)

# 5. Idempotent upload + ingestion
curl -s -X POST localhost:8000/api/v1/documents -H "Authorization: Bearer $T" \
  -F file=@tests/fixtures/sample_policy.pdf -F allowed_roles=employee,hr_admin | tee /tmp/up1.json
curl -s -X POST localhost:8000/api/v1/documents -H "Authorization: Bearer $T" \
  -F file=@tests/fixtures/sample_policy.pdf -F allowed_roles=employee,hr_admin | tee /tmp/up2.json   # duplicate:true, same ids
JOB=$(jq -r .job_id /tmp/up1.json); sleep 5; curl -s localhost:8000/api/v1/jobs/$JOB -H "Authorization: Bearer $T"   # COMPLETED
docker compose exec postgres psql -U rag -d rag -c \
  "SELECT count(*) AS docs FROM documents; SELECT count(*) AS jobs FROM ingestion_jobs; SELECT count(*) AS chunks FROM chunks;"

# 6. Reliability drills
docker compose stop redis && curl -s -X POST localhost:8000/api/v1/documents -H "Authorization: Bearer $T" -F file=@tests/fixtures/other.pdf -F allowed_roles=hr_admin
docker compose start redis   # within RECONCILER_INTERVAL_S the job moves PENDING -> QUEUED -> COMPLETED
curl -s -X POST localhost:8000/api/v1/documents -H "Authorization: Bearer $T" -F file=@tests/fixtures/corrupt.pdf -F allowed_roles=hr_admin   # -> DLQ
docker compose exec postgres psql -U rag -d rag -c "SELECT job_id, error_class, attempts FROM dead_letter_jobs;"
curl -s -X POST localhost:8000/api/v1/jobs/$CORRUPT_JOB/replay -H "Authorization: Bearer $T"   # 202, lands in DLQ again

# 7. Re-embedding migration (mock provider, dry run then real)
python scripts/reembed.py --provider mock --target-model mock-768 --target-dim 768 --dry-run
pytest tests/integration/test_reembed.py -q

# 8. Fail-fast dimension check
docker compose run --rm -e EMBEDDING_DIM=1536 api python -m app.providers.startup_checks ; echo "exit=$?"   # non-zero, mismatch message
```

Exit criteria: all commands succeed as annotated; `pytest -q` shows 0 failures; `tests/unit/test_import_boundaries.py` green.

## Handoff notes (fill in as tasks complete)

- _empty_
