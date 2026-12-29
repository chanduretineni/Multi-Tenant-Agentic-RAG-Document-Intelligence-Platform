# 02 — Phase 1: Foundation and Fault-Tolerant Ingestion

Prerequisite reading: [`01-architecture-and-schema.md`](01-architecture-and-schema.md) (sections referenced as `01 §N`).

**Phase goal:** a running stack (Postgres+pgvector, Redis, MinIO, FastAPI, Celery worker, Celery Beat) with JWT/API-key auth, idempotent upload, sync Celery ingestion that writes embedded chunks, a stale-job reconciler, a persistent DLQ with replay, and tests proving each reliability property.

**Rules for every task below:** one task at a time; run that task's checks before the next; update its `Status` line when done; add any context the next task needs to the "Handoff notes" section at the bottom of this file. **Git:** work on branch `dev`; after a task's checks pass, make one commit (`feat(P1-Txx): ...`) and `git push origin dev` before starting the next task.

---

## P1-T01 — Repo scaffolding and tooling

- **Intent:** a reproducible Python 3.12 project with lint, type-check and test commands, so every later task has a green baseline.
- **Expected outcomes:** `make lint`, `make typecheck`, `make test-unit` run (with zero tests initially passing a smoke test); `.env.example` documents every variable from `01 §3`.
- **Todo:**
  1. Create `pyproject.toml` (project `rag-platform`, `requires-python = ">=3.12,<3.13"`). Runtime deps: `fastapi`, `uvicorn[standard]`, `pydantic>=2`, `pydantic-settings`, `sqlalchemy[asyncio]>=2.0`, `asyncpg`, `psycopg[binary,pool]>=3`, `alembic`, `pgvector`, `celery[redis]`, `redis`, `boto3`, `pymupdf`, `openai`, `httpx`, `sentence-transformers`, `langgraph`, `langgraph-checkpoint-postgres`, `pyjwt`, `structlog`, `langfuse`, `python-multipart`, `tenacity`. Extras: `cohere` (optional extra `cohere`), `dev` (`pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `mypy`, `reportlab`, `locust`, `types-boto3`, `fakeredis` not used — integration tests use real Redis). **Pin exact versions** at implementation time (resolve once, record in `pyproject.toml`).
  2. `torch` is **not** in `pyproject.toml`; create `requirements/torch-cpu.txt` with an exact pinned `torch==<ver>+cpu` line installed with `pip install --index-url https://download.pytorch.org/whl/cpu -r requirements/torch-cpu.txt` **before** `pip install -e ".[dev]"` (used by Dockerfile, CI and `make install`).
  3. Configure `[tool.ruff]` (line length 100, rules `E,F,I,UP,B,ASYNC,S` with `S101` ignored in tests), `[tool.mypy]` (strict for `app/`), `[tool.pytest.ini_options]` (`asyncio_mode = "auto"`, markers `unit`, `integration`, `tier1_eval`, `slow`, `testpaths = ["tests"]`).
  4. Create `Makefile` targets: `install`, `lint`, `typecheck`, `test-unit`, `test-int`, `test-all`, `up`, `down`, `migrate`, `logs`, `dev-api` (`uvicorn app.main:app --reload --port 8000` on the host), `dev-worker` (`celery -A app.worker.celery_app worker -Q ingestion -c 1`), `dev-beat`, `seed`, `eval-t1`, `eval-t2`, `loadtest-mock`, `loadtest-live`.
  5. Create `.gitignore` (venv, `__pycache__`, `.env`, `evals/reports/*` except `.gitkeep`, `.hf_cache`), `.env.example`, and empty package skeletons from `01 §2` (`app/**/__init__.py`).
  6. Add `tests/unit/test_smoke.py` (imports `app`).
  7. Create `tests/fixtures/` and `scripts/make_fixtures.py` (reportlab with `rl_config.invariant = 1` for deterministic bytes): `sample_policy.pdf` (3 pages, headings, contains `POL-SEC-014` and `POL-SEC-019` on different pages), `other.pdf` (1 page, distinct content so its SHA-256 differs), `corrupt.pdf` (truncated bytes starting with `%PDF-`), `image_only.pdf` (no text layer), `sample_policy.md`. Commit the generated files (same "committed, never regenerated in CI" rule as the demo corpus). Tasks T07–T11 and their verification commands rely on these.
- **Relevant context:** `01 §2` directory tree, `01 §3` env table.
- **Verify:** `make install && make lint && make typecheck && make test-unit`.
- **Status:** `[x] done` — verified with `ruff check .`, `ruff format --check .`, `mypy app`, `pytest -m unit` (1 passed), `python scripts/make_fixtures.py --check`, `torch.version.cuda is None`, `make lint`, `make typecheck`, `make test-unit`.

## P1-T02 — Settings and structured logging

- **Intent:** one validated config object and JSON logs with `request_id`/`tenant_id` correlation from the first line of code.
- **Expected outcomes:** app refuses to start with missing/short secrets; every log line is JSON and carries bound context vars.
- **Todo:**
  0. **LangGraph strict msgpack:** add `LANGGRAPH_STRICT_MSGPACK: bool = True` to `Settings` (the variable is already in `.env.example` from P1-T01; P1-T03 adds it to the compose `environment:`). `app/config.py` exports it with `os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")` at import time, before any `langgraph` import can happen. Validator: when `APP_ENV == "prod"` the value must be `true` (else refuse to start). Test in `tests/unit/test_config.py`: default is true, prod + false is rejected, `os.environ` carries the value after `get_settings()`.
  1. `app/config.py`: `Settings(BaseSettings)` exposing every variable in `01 §3` with types, defaults and validators (secrets >= 32 chars; `EMBEDDING_DIM` in `{384, 768, 1024, 1536}` and <= 2000; comma-separated role lists parsed into `frozenset[str]`; `LLM_PROVIDER`, `EMBEDDING_PROVIDER`, `RERANKER_PROVIDER` as `Literal`). `get_settings()` with `functools.lru_cache`.
  2. `app/logging_config.py`: `configure_logging(settings)` using `structlog` with `merge_contextvars`, `add_log_level`, `TimeStamper(fmt="iso")`, `JSONRenderer`; stdlib logging routed through structlog; helper `bind_request_context(request_id, tenant_id, sub)`.
  3. `app/core/errors.py`: `AppError(code, http_status, message)` plus subclasses `Unauthenticated`, `Forbidden`, `NotFound`, `Conflict`, `PayloadTooLarge`, `UnsupportedMedia`, `RateLimited(retry_after_s)`, `UpstreamUnavailable`; exception handler functions `register_exception_handlers(app)` (called from `create_app()` created in P1-T05) producing the `01 §6` error envelope.
  4. Unit tests: `tests/unit/test_config.py` (short secret rejected, role parsing), `tests/unit/test_logging.py` (bound `tenant_id` appears in JSON output).
- **Relevant context:** `01 §3`, error envelope in `01 §6`.
- **Verify:** `pytest tests/unit/test_config.py tests/unit/test_logging.py -q`.
- **Status:** `[x] done` — verified with `pytest tests/unit/test_config.py tests/unit/test_logging.py -q` (8 passed) and `pytest -m unit -q` (10 passed).

## P1-T03 — Docker Compose, Dockerfile, MinIO bucket init

- **Intent:** one command brings up all infra and the three app processes with health checks.
- **Expected outcomes:** `docker compose up -d` yields healthy `postgres`, `redis`, `minio` and a completed `minio-init`; the app image builds; the `app` profile services are defined and validated but are only started in P1-T11 once their entrypoints exist.
- **Todo:**
  1. `Dockerfile` (multi-stage, `python:3.12-slim`): builder installs `requirements/torch-cpu.txt` with `--index-url https://download.pytorch.org/whl/cpu`, then `pip install .`; runtime stage copies site-packages, creates non-root user, sets `HF_HOME=/opt/hf`, and runs `python scripts/download_models.py` (add this script: downloads `BAAI/bge-small-en-v1.5` and `cross-encoder/ms-marco-MiniLM-L-6-v2` via `sentence_transformers`) so the image runs offline. Default `CMD` is uvicorn; worker/beat override `command` in compose.
  2. `docker-compose.yml` services: `postgres` (`image: ${PGVECTOR_IMAGE:-pgvector/pgvector:pg16}`, healthcheck `pg_isready`, volume, `shm_size: 256mb`), `redis` (`redis:7-alpine`, healthcheck `redis-cli ping`), `minio` (+ healthcheck), `minio-init` (`minio/mc`, creates `${S3_BUCKET}` idempotently), `migrate` (runs `alembic upgrade head` then `python scripts/init_checkpointer.py` — checkpointer script is added in phase 2; for now only alembic), `api` (`depends_on` migrate completed), `worker` (`celery -A app.worker.celery_app worker -Q ingestion -c 2 --loglevel=INFO`), `beat` (`celery -A app.worker.celery_app beat`). All app services use `env_file: .env` and override the host-side URLs with in-network ones via `environment:` (`postgres:5432`, `redis:6379`, `minio:9000`). **Staging:** `migrate`, `api`, `worker` and `beat` carry `profiles: ["app"]`, so `docker compose up -d` starts only the infra (`postgres`, `redis`, `minio`, `minio-init`) until their entrypoints exist; P1-T11 enables them with `COMPOSE_PROFILES=app`. `docker compose --profile app config -q` validates the whole file. Publish ports for host-run tests and tools: Postgres `5433:5432`, Redis `6380:6379`, MinIO `9000:9000` and console `9001:9001`, API `8000:8000`; `.env.example` provides a second set of host-side URLs (`localhost:5433`, `localhost:6380`, `localhost:9000`) used when running `pytest`/scripts outside containers, selected by `APP_ENV=local` vs container env.
  3. Document in `README.md` stub: `cp .env.example .env && make up`. `make up` = `docker compose up -d`; `.env.example` pins `PGVECTOR_IMAGE=pgvector/pgvector:0.8.7-pg16` and sets `LANGGRAPH_STRICT_MSGPACK=true` (see P1-T02).
- **Relevant context:** `01 §1` architecture, `01 §3` env, torch CPU guardrail.
- **Verify:** `docker compose --profile app config -q && docker compose up -d && docker compose ps` (postgres, redis, minio `healthy`; minio-init exited 0); `docker build -t rag-platform:dev .` succeeds and `docker run --rm rag-platform:dev python -c "import torch; print(torch.version.cuda)"` prints `None` (CPU-only); `docker compose exec postgres psql -U rag -d rag -c "CREATE EXTENSION IF NOT EXISTS vector; SELECT extversion FROM pg_extension WHERE extname='vector';"` shows `>= 0.8.7` for the pinned image. `api`/`worker`/`beat` are verified in P1-T11.
- **Status:** `[x] done` — verified with `docker compose --profile app config -q`, `docker compose up -d`, `docker compose ps` (postgres, redis, minio healthy; minio-init exited 0), `docker build -t rag-platform:dev .`, CPU torch check printing `None`, and pgvector version `0.8.7`.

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
- **Status:** `[x] done` — verified with `alembic upgrade head` → `alembic downgrade base` → `alembic upgrade head` (all exit 0) against compose Postgres on `5433`, `pytest tests/integration/test_schema.py -q` (8 passed), `docker compose exec postgres psql -U rag -d rag -c "\d chunks"` (`vector(384)`, HNSW/GIN/tenant indexes, `ck_chunks_pages`), `ruff check .`, `ruff format --check .`, `mypy app`.

## P1-T05 — Auth: AuthContext ContextVar, JWT, API keys, middleware

- **Intent:** a single, fail-closed identity path feeding a request-scoped ContextVar used by every later security decision.
- **Expected outcomes:** requests without valid credentials get `401`; `GET /api/v1/whoami` (temporary debug route, removed or kept behind `APP_ENV != prod`) returns the resolved context; JWT and API key produce identical `AuthContext`.
- **Todo:**
  1. `app/core/context.py`: `AuthContext` (frozen dataclass), `auth_ctx` ContextVar, `get_auth_context()`, `set_auth_context()` returning reset token.
  2. `app/auth/jwt_auth.py`: `verify_jwt(token, settings) -> AuthContext` per `01 §7` (HS256 pinned, required claims, issuer check, roles pattern validation).
  3. `app/auth/api_keys.py`: `generate_api_key(tenant_id, sub, roles, ttl)` → returns plaintext once + row values (`key_prefix`, `key_hash` = `HMAC_SHA256(API_KEY_HMAC_SECRET, full_key)`); `async resolve_api_key(session, raw_key) -> AuthContext` (prefix lookup, `hmac.compare_digest`, revoked/expired checks, dummy-compare on unknown prefix).
  4. `app/auth/middleware.py`: `RequestIdMiddleware` and `AuthContextMiddleware` as pure ASGI classes (see `01 §7`); public path allow-list `/healthz`, `/readyz`, `/docs`, `/openapi.json`; exactly-one-credential rule; binds `tenant_id`/`sub` into structlog contextvars; resets ContextVar in `finally`.
  5. `app/auth/deps.py`: `require_auth()` (returns `AuthContext`), `require_roles(*allowed)` dependency raising `Forbidden`.
  5a. **Minimal runnable app (so T05–T10 can be exercised live before T11):** create `app/main.py::create_app()` now with `configure_logging`, `RequestIdMiddleware` → `AuthContextMiddleware` (in that order), `register_exception_handlers(app)`, `GET /healthz` (always 200, no deps) and the temporary `GET /api/v1/whoami` router (`app/api/routers/debug.py`, mounted only when `APP_ENV != "prod"`), and module-level `app = create_app()`. No lifespan resources yet; later tasks add routers (T07, T10) and T06 adds the lifespan checks; T11 finalizes `readyz`, the full lifespan wiring and the router set.
  5b. **Dev-process rule for T05–T10:** live checks run as host processes against the compose infra on its published ports (`make dev-api`, `make dev-worker`, `make dev-beat`, with `APP_ENV=local` host URLs from `.env`). App containers are not started until T11.
  6. `scripts/issue_token.py` (`--tenant acme_corp --sub alice --roles employee,legal --ttl-minutes 60`, prints a JWT) and `scripts/create_api_key.py` (inserts into `api_keys`, prints the plaintext key once).
  7. Tests: `tests/unit/test_jwt_auth.py` (expired → rejected; missing `exp` → rejected; wrong secret; `alg=none`; wrong issuer; empty roles), `tests/unit/test_api_key_hash.py` (HMAC determinism, wrong key rejected), `tests/integration/test_auth_middleware.py` (no creds → 401; both creds → 401; revoked key → 401; expired key → 401; JWT and key yield equal `AuthContext`; ContextVar is reset after the request; streaming response still sees the context).
- **Relevant context:** `01 §7`; rules: HMAC not bcrypt, `compare_digest`, strict `exp`, fail closed.
- **Verify:** `pytest tests/unit/test_jwt_auth.py tests/unit/test_api_key_hash.py tests/integration/test_auth_middleware.py -q`; manual: `curl -i localhost:8000/api/v1/whoami` → 401; with `$(python scripts/issue_token.py ...)` → 200 with tenant/roles.
- **Status:** `[x] done` — verified with `ruff check .`, `ruff format --check .`, `mypy app`, `pytest -m unit -q` (43 passed), `pytest -m integration -q` (25 passed, includes all T04 and T05 integration tests), the T05 verify command (unit + integration auth tests), and a live host `uvicorn` check: `whoami` without credentials → 401, with `issue_token.py` JWT → 200, with `create_api_key.py` key → 200.

## P1-T06 — Embedding provider interface and fail-fast dimension check

- **Intent:** swappable embedders (local bge default, OpenAI-compatible, mock) with a startup guard that prevents mixed-dimension corruption.
- **Expected outcomes:** API and worker both fail at startup (non-zero exit, clear log) when embedder dim != DB column dim, pgvector < 0.8.0, or (strict mode) stored `embedding_model` differs from the active model.
- **Todo:**
  1. `app/providers/embeddings/base.py`: `class Embedder(Protocol)` with `model_name: str`, `dim: int`, `embed_documents(texts: list[str]) -> list[list[float]]` (sync, batched), `embed_query(text: str) -> list[float]` (sync), and `async aembed_query(text)` implemented in a shared `AsyncEmbedderMixin` via `asyncio.to_thread`.
  2. `local_st.py`: `LocalSentenceTransformerEmbedder` (lazy model load, `normalize_embeddings=True`, `batch_size=EMBED_BATCH_SIZE`, applies `EMBEDDING_QUERY_PREFIX` to queries only, thread-safe single model instance, `device="cpu"`).
  3. `openai_compat.py`: `OpenAICompatEmbedder` using sync `openai.OpenAI(base_url, api_key)` and `embeddings.create(model, input=batch, dimensions=EMBEDDING_DIM when model supports it)`; maps `RateLimitError`/`APIConnectionError`/5xx to `TransientProviderError` and 4xx to `PermanentProviderError` (classes in `app/providers/errors.py`).
  4. `mock.py`: `MockEmbedder` — deterministic hash-seeded unit vectors of size `EMBEDDING_DIM` (stable across processes; for unit tests and load tests only).
  5. `app/providers/factory.py`: `build_embedder(settings)`.
  6. `app/providers/startup_checks.py`: `verify_pgvector_version(conn, recommended)` (hard floor: `extversion >= 0.8.0` else `StartupCheckError`, because iterative scan needs it; if below `PGVECTOR_RECOMMENDED_VERSION` (default `0.8.7`) only log WARNING `pgvector_below_recommended`, since RDS may lag; versions compared as integer tuples), `verify_embedding_dim(embedder, conn)` (read `atttypmod` of `chunks.embedding` via `pg_attribute`; embed a probe string; compare `len(vec)`, `embedder.dim`, `Settings.EMBEDDING_DIM`, DB dim — all four must match), `verify_embedding_model_consistency(conn, embedder, strict)` (`SELECT DISTINCT embedding_model FROM chunks`). Provide sync variants (worker/scripts) and async variants (API lifespan) sharing one pure comparison function.
  7. Wire: API `lifespan` in `app/main.py` runs the async checks; Celery `worker_ready`/`worker_process_init` signal in `app/worker/celery_app.py` runs the sync checks and calls `sys.exit(1)` on failure.
  8. Tests: `tests/unit/test_embedder_mock.py` (determinism, dim, unit norm), `tests/unit/test_dim_check_logic.py` (mismatch matrix), `tests/integration/test_startup_checks.py` (migrate with dim 384, run check with a `MockEmbedder(dim=1536)` → `StartupCheckError`; matching dim passes; insert chunk with model A then strict check with model B → fails).
- **Relevant context:** `01 §0` dimension policy, `01 §3` embed vars.
- **Verify:** `pytest tests/unit/test_embedder_mock.py tests/unit/test_dim_check_logic.py tests/integration/test_startup_checks.py -q`; manual negative test: `docker compose run --rm -e EMBEDDING_DIM=1536 api python -m app.providers.startup_checks` (and `EMBEDDING_DIM=1536 docker compose up api`) → exits non-zero with `StartupCheckError: embedding dimension mismatch (embedder=384, db=...)`.
- **Status:** `[x] done` — verified with `pytest tests/unit/test_embedder_mock.py tests/unit/test_dim_check_logic.py tests/integration/test_startup_checks.py -q` (15 passed), `pytest -m unit -q` (52 passed), `pytest -m integration -q` (31 passed), `python -m app.providers.startup_checks` (exit 0), and negative check with `EMBEDDING_DIM=1536` exiting non-zero (exit 1) with `StartupCheckError: embedding dimension mismatch`.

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
- **Status:** `[x] done` — verified with `pytest tests/integration/test_upload.py tests/unit/test_hashing.py -q` (14 passed), `pytest -m unit -q` (57 passed), and `pytest -m integration -q` (40 passed).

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
- **Status:** `[x] done` — verified with `pytest tests/unit/test_chunker.py tests/unit/test_pdf_parser.py tests/unit/test_markdown_parser.py tests/unit/test_id_tokens.py tests/integration/test_fts_id_tokens.py -q` (24 passed; FTS test ran against compose Postgres on `5433`), `ruff check .`, `ruff format --check .`, `mypy app`.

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
- **Verify:** `pytest tests/integration/test_ingestion_pipeline.py tests/integration/test_ingestion_failures.py tests/unit/test_import_boundaries.py -q`; live: `docker compose up -d` (infra only) plus host processes `make dev-api` and `make dev-worker`, upload `tests/fixtures/sample_policy.pdf` (the demo PDFs in `data/demo/` do not exist until P2-T10), `watch curl -s localhost:8000/api/v1/jobs/$JOB` shows `QUEUED → PROCESSING → COMPLETED`; filter the worker's JSON log output in its terminal with `jq 'select(.job_id=="'$JOB'")'`.
- **Status:** `[x] done` — verified with `pytest tests/integration/test_ingestion_pipeline.py tests/integration/test_ingestion_failures.py tests/unit/test_import_boundaries.py -q` (15 passed), `ruff check .`, `ruff format --check .`, `mypy app`, `pytest -m unit -q` (82 passed), `pytest -m integration -q` (54 passed), plus a live host check (API + `celery ... -P solo` against compose infra): `sample_policy.pdf` upload → `QUEUED` → `COMPLETED` with 6 chunks; `corrupt.pdf` → `DLQ` in 1 attempt with a `dead_letter_jobs` row.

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
- **Verify:** `pytest tests/integration/test_reconciler.py tests/integration/test_replay.py -q`; chaos check (manual, **host processes** via `make dev-api`, `make dev-worker`, `make dev-beat` against compose infra; app containers do not exist until T11): `docker compose stop redis`, upload (job stays `PENDING`), `docker compose start redis`, wait one interval, job reaches `COMPLETED`; kill the host worker mid-ingest of a large file (`pkill -9 -f "celery.*worker"` / Windows: `taskkill /F /IM celery.exe`), restart `make dev-worker`, job completes after `PROCESSING_STALE_S` via the reconciler (set `PROCESSING_STALE_S=30` in `.env` for the drill). The container-based variant (`docker compose kill -s KILL worker`) is repeated in the Phase 1 gate after T11.
- **Status:** `[ ] pending`

## P1-T11 — Phase-1 hardening, health endpoints and verification gate

- **Intent:** finish operability pieces and prove the whole phase.
- **Expected outcomes:** `/healthz` and `/readyz` behave per `01 §6.6`; full test suite green; exit checklist signed off.
- **Todo:**
  1. `app/api/routers/health.py`: `/healthz` (always 200), `/readyz` (Postgres `SELECT 1`, Redis `PING`, `S3Storage.head_bucket()`, startup checks flag; `503` with failing component names otherwise).
  2. `app/main.py`: finalize the `create_app()` created in P1-T05 — keep middleware order (`RequestIdMiddleware` → `AuthContextMiddleware`), mount the final router set under `/api/v1` (documents, jobs, health; keep `debug.py` only when `APP_ENV != "prod"`), and complete the lifespan (settings, logging, engines, embedder, startup checks, `app.state`, clean shutdown). Before this task the app already runs on the host (P1-T05 5a); after it, the same app runs in the `api` container.
  3. `Makefile`: `make test-all` runs unit then integration; `make smoke` runs the curl script `scripts/smoke_phase1.sh` (issue token → upload → poll job → list documents).
  4. Update `README.md` quickstart with real commands.
  5. **Enable the app containers:** add `COMPOSE_PROFILES=app` to `.env.example` (see P1-T03 staging); then `docker compose up -d --build` must bring up `migrate` (exit 0), `api`, `worker`, `beat`, and `curl localhost:8000/healthz` returns `200`, `docker compose logs worker` shows registered tasks `ingest_document` and `reconcile_stale_jobs`, and `docker compose logs beat` shows the reconciler schedule.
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
docker compose exec postgres psql -U rag -d rag -c "SELECT extversion FROM pg_extension WHERE extname='vector';"   # >= 0.8.0 hard floor; 0.8.7 for the pinned image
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
docker compose kill -s KILL worker && docker compose up -d worker   # worker crash drill (containers exist after T11); in-flight job recovers via reconciler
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

### P1-T01
- **Environment:** system Python is 3.11 (3.12 not installed); the project venv is `.venv` created with `uv venv --python 3.12 .venv` (CPython 3.12.14). Activate with `.venv\Scripts\activate` or put `.venv\Scripts` first on `PATH`. Install order: `uv pip install --index-url https://download.pytorch.org/whl/cpu -r requirements/torch-cpu.txt`, then `uv pip install --extra-index-url https://download.pytorch.org/whl/cpu -e ".[dev,cohere]"`.
- **`make` is not installed** on this Windows machine. The `Makefile` is written for Linux/CI/Docker, but locally run the underlying commands (e.g. `ruff check .`, `mypy app`, `pytest -m unit -q`, `uvicorn app.main:app --reload --port 8000`). Install GNU Make (e.g. `winget install ezwinports.make`) if you want to use the targets.
- **Docker daemon was not running** (Rancher Desktop) when T01 ran; start it before P1-T03. `docker` CLI 29.1.4 is on PATH.
- **Pinned versions** (all exact in `pyproject.toml`; `torch==2.16.0+cpu` in `requirements/torch-cpu.txt`): fastapi 0.169.1, pydantic 2.14.4, sqlalchemy 2.1.10, asyncpg 0.32.0, psycopg 3.3.11, alembic 1.20.1, pgvector 0.5.1, celery 5.6.3, redis 6.4.0, boto3 1.45.8, pymupdf 2.3 (import as `pymupdf`, not `fitz`), langgraph 1.3.6, langgraph-checkpoint-postgres 3.3.0, langfuse 5.3.0, sentence-transformers 6.3.0. SQLAlchemy is 2.1.x, so re-check any 2.0-only API assumptions when writing `app/db/*`.
- **`.env.example`** contains every variable from `01 §3` (verified by script) with HOST-side URLs (`localhost:5433`, `localhost:6380`, `localhost:9000`). P1-T03 compose must override these with in-network hostnames via `environment:`. Deviations from the `01 §3` defaults: `LLM_PROVIDER=mock` (safe first run), `JWT_ISSUER=rag-platform`, placeholder secrets are 43+ chars so the T02 length validator accepts them. `COMPOSE_PROFILES=app` is intentionally absent until P1-T11.
- **Tooling config:** ruff excludes `*.md` because the existing `README.md` stub is UTF-16 (it is replaced in P3-T07); `[tool.mypy]` is strict with the `pydantic.mypy` plugin; `asyncio_default_fixture_loop_scope = "function"` is set to silence the pytest-asyncio warning.
- **Fixtures:** `scripts/make_fixtures.py` writes `tests/fixtures/{sample_policy.pdf,other.pdf,corrupt.pdf,image_only.pdf,sample_policy.md}`; `--check` verifies byte-for-byte determinism. `sample_policy.pdf` has `POL-SEC-014` on page 1 and `POL-SEC-019` on page 3; `image_only.pdf` yields empty text; `corrupt.pdf` starts with `%PDF-` and raises `FileDataError` in pymupdf (map to `CorruptDocument` in T08).
- **Makefile:** includes later-phase targets (`seed`, `eval-t*`, `loadtest-*`) whose scripts do not exist yet; `make smoke` is added in P1-T11.
- **File encoding gotcha:** on this machine PowerShell 5 `Set-Content -Encoding utf8` writes a BOM; write source files with the editor tools or `[System.IO.File]::WriteAllText(path, text, New-Object System.Text.UTF8Encoding($false))`. `write_file` cannot write `.gitignore` (blocked by its own ignore rules); use the shell.
- **Plan-file editing gotcha:** do not issue several edits to the same plan file in one parallel batch; two earlier batches lost edits this way (re-applied and re-verified).

### P1-T02
- **Config & Settings:** `app/config.py` exports `LANGGRAPH_STRICT_MSGPACK` to `os.environ` on module load and validates that it is `true` when `APP_ENV == 'prod'`. Secret fields (`JWT_SECRET`, `API_KEY_HMAC_SECRET`) enforce >= 32 characters; `EMBEDDING_DIM` is strictly constrained to `{384, 768, 1024, 1536}` and `<= 2000`; `UPLOAD_ROLES` and `APPROVER_ROLES` parse comma-separated strings to `frozenset[str]`. `get_settings()` is cached via `lru_cache`.
- **Logging:** `app/logging_config.py::configure_logging()` sets up structlog with JSON rendering (or console when `LOG_JSON=false`), timestamps, log levels, exception info formatting, contextvars merging, and routes stdlib logging into structlog. `bind_request_context()` and `clear_request_context()` manage request-scoped correlation IDs.
- **Errors:** `app/core/errors.py` provides `AppError` and specialized subclasses (`Unauthenticated`, `Forbidden`, `NotFound`, `Conflict`, `PayloadTooLarge`, `UnsupportedMedia`, `RateLimited`, `UpstreamUnavailable`) and `register_exception_handlers()` rendering the standard `01 §6` error envelope (`{"error": {"code": "...", "message": "...", "request_id": "..."}}`).

### P1-T03
- **Compose Services:** `docker-compose.yml` configures `postgres` (`pgvector/pgvector:0.8.7-pg16`, port 5433), `redis` (`redis:7-alpine`, port 6380), `minio` (`minio/minio:latest`, ports 9000/9001), and `minio-init` (`minio/mc:latest`, creates `${S3_BUCKET}` idempotently). App services (`migrate`, `api`, `worker`, `beat`) are staged under `profiles: ["app"]` with in-network service URLs and `LANGGRAPH_STRICT_MSGPACK="true"`.
- **Dockerfile:** Multi-stage `python:3.12-slim` image installing CPU-only torch wheel from `requirements/torch-cpu.txt` before package dependencies. Includes offline model pre-caching via `scripts/download_models.py` into `/opt/hf` (`BAAI/bge-small-en-v1.5` and `cross-encoder/ms-marco-MiniLM-L-6-v2`) and runs as non-root `appuser` (UID 1000).
- **Stub Entrypoints:** Minimal runnable `app/main.py` (`GET /healthz`) and `app/worker/celery_app.py` prevent crash loops and provide early test targets.

### P1-T04
- **Run commands from the venv:** on this machine `python` on `PATH` is 3.11; use `$env:Path = "$PWD\.venv\Scripts;$env:Path"` (or call `.venv\Scripts\*.exe`). `make` is still not installed, so the `make lint`/`make typecheck` targets are run as their underlying commands (`ruff check . && ruff format --check .`, `mypy app`).
- **DB layer:** `app/db/session_async.py` and `session_sync.py` expose `build_*_engine(url)` plus cached `get_*_engine()` / `get_*_sessionmaker()` (lazy, no import-time engine). Sync engine registers `pgvector.psycopg.register_vector` on every `connect`; this requires the `vector` extension to exist, which is why `migrations/env.py` uses a plain `create_engine(..., NullPool)` instead of the sync factory. The async engine does **not** register a pgvector codec (retrieval in P2 uses raw SQL with `CAST(:q AS vector)`; do not read the `Chunk.embedding` column through the async ORM).
- **Models:** no `relationship()`s are declared, so the ORM unit of work does not order FK inserts; flush parents first (see `test_orm_roundtrip_sync_with_vector_and_generated_tsv`). `Chunk.embedding` dimension is read from `get_settings().EMBEDDING_DIM` at import time; `content_tsv` is a `Computed` column (never written).
- **Migrations:** `0001`–`0003` are raw `op.execute` DDL copied from `01 §4` with explicit constraint names matching `Base.metadata` naming convention (`pk_`, `fk_<table>_<col>_<ref>`, `uq_`, `ck_<table>_<name>`). `0002` formats `vector(<EMBEDDING_DIM>)` from `Settings`. `0001` downgrade drops the `vector` extension (clean base). Alembic is invoked programmatically with `cfg.attributes["sqlalchemy_url"]` to target a different database; otherwise `Settings.DATABASE_URL_SYNC` is used.
- **Integration fixtures (`tests/integration/conftest.py`):** session-scoped `test_db_urls` creates `rag_test_<hex>` on the compose server, migrates to head, and drops it at teardown; `sync_engine` is session-scoped (built via `build_sync_engine`); `async_engine` is **function-scoped** (asyncpg connections are bound to one event loop); autouse fixture `TRUNCATE`s every public table except `alembic_version` after each test. Each integration test module must set `pytestmark = pytest.mark.integration`.
- **Tests added beyond the plan list:** ORM roundtrip with a vector + generated tsvector (sync) and an async ORM read, to prove both engines and `register_vector`.

### P1-T05
- **Auth path:** `app/core/context.py` (`AuthContext`, `auth_ctx`, `get_auth_context()` raises `Unauthenticated`, `set_auth_context()` returns the reset token, shared `ROLE_PATTERN`). `app/auth/jwt_auth.py::verify_jwt` pins `algorithms=["HS256"]`, requires `exp,sub,tenant_id,roles`, checks issuer, `leeway=0`, validates roles (`^[a-z_]{2,32}$`, non-empty list) and `tenant_id` (`^[a-z0-9_]{3,64}$`); every failure is a generic `Unauthenticated`. `issue_jwt()` lives in the same module and is used by `scripts/issue_token.py`.
- **API keys:** `app/auth/api_keys.py`: format `rk_<prefix8>_<secret43>` is parsed with fixed lengths (the urlsafe alphabet contains `_`). `resolve_api_key` always performs exactly one `hmac.compare_digest` (against a 32-byte zero dummy hash for malformed/unknown prefixes) before checking `revoked_at`/`expires_at`. `generate_api_key` returns a `GeneratedApiKey` (plaintext + `tenant_id/sub/roles/key_prefix/key_hash/expires_at`). `scripts/create_api_key.py` also inserts the tenant row (`ON CONFLICT DO NOTHING`) because `api_keys.tenant_id` is a foreign key.
- **Middleware:** `app/auth/middleware.py` has pure ASGI `RequestIdMiddleware` (accepts a sane `X-Request-ID`, else a uuid4 hex; echoes it; stores it in `scope["state"]["request_id"]`; clears structlog contextvars in `finally`) and `AuthContextMiddleware` (public paths `/healthz`, `/readyz`, `/docs`, `/openapi.json`; exactly one of `Authorization: Bearer` / `X-API-Key`; writes the `01 §6` 401 envelope with `WWW-Authenticate: Bearer`; `auth_ctx.reset(token)` and structlog unbind in `finally`; non-HTTP/non-lifespan scopes are rejected). A DB error during API-key lookup propagates as a 500 (fail closed). `AuthContextMiddleware(session_factory=...)` takes a callable returning an `async_sessionmaker` (default `get_async_sessionmaker`) so tests can point it at the throwaway DB.
- **App:** `create_app(session_factory=None)` adds `AuthContextMiddleware` then `RequestIdMiddleware` (Starlette prepends, so RequestId is outermost), mounts `app/api/routers/debug.py` (`GET /api/v1/whoami`) when `APP_ENV != "prod"`. `app/auth/deps.py`: async `require_auth()` and `require_roles(*allowed)`.
- **Tests:** unit `test_jwt_auth.py` (also HS512, missing/wrong issuer, bad roles/tenant), `test_api_key_hash.py` (includes a spy proving one `compare_digest` call on unknown/malformed keys); integration `test_auth_middleware.py` uses `httpx.ASGITransport` against `create_app(...)` with extra probe routes (streaming, `require_roles`) added inside the test. `scripts/` are not type-checked (`mypy app` only) but are covered by `ruff`.

### P1-T06
- **Embedder interface:** `app/providers/embeddings/base.py` (`Embedder` Protocol, `AsyncEmbedderMixin` using `asyncio.to_thread`), `mock.py` (`MockEmbedder` with hashlib-seeded deterministic unit vectors), `local_st.py` (`LocalSentenceTransformerEmbedder` with lazy thread-safe singleton, CPU device pinning, and `EMBEDDING_QUERY_PREFIX` on `embed_query` only), `openai_compat.py` (`OpenAICompatEmbedder` with batching and error classification into `TransientProviderError`/`PermanentProviderError`), `factory.py` (`build_embedder`).
- **Startup checks:** `app/providers/startup_checks.py` checks pgvector extension >= 0.8.0 (hard floor) with warning below recommended, validates exact match across `(probe_len, embedder.dim, settings.EMBEDDING_DIM, chunks.embedding atttypmod)`, and checks model consistency in strict mode. Exposes sync and async verification functions and `python -m app.providers.startup_checks` CLI module.
- **Lifespan & Worker wiring:** `app/main.py::create_app` lifespan runs async startup checks and attaches `app.state.embedder`; `app/worker/celery_app.py` runs sync startup checks on worker init/ready signals.

### P1-T07
- **S3 storage:** `app/storage/s3.py` provides `S3Storage` with sync `boto3` client, `put_fileobj`, `get_bytes`, `head_bucket`, and factory/cached singleton `get_s3_storage()`.
- **Hashing & Utilities:** `app/core/hashing.py` provides `sha256_stream` (streaming SHA-256 + size byte calculation with `PayloadTooLarge` threshold enforcement), `roles_hash`, `normalize_query`, and `slugify`.
- **Upload Service:** `app/ingestion/upload_service.py::handle_upload` validates caller role against `settings.UPLOAD_ROLES`, validates `allowed_roles` format, checks magic bytes (`%PDF-` or UTF-8 markdown), spools to temporary file while computing sha256/size, checks fast-path existing document, uploads to MinIO via `anyio.to_thread.run_sync`, executes atomic `INSERT ... ON CONFLICT DO NOTHING` for `documents` + `ingestion_jobs(PENDING)`, and attempts post-commit Celery enqueue (CAS `PENDING -> QUEUED`).
- **API Endpoints:** `app/api/routers/documents.py` implements `POST /documents` (returns 202 for new, 200 for duplicate), `GET /documents` (tenant + ACL filtered), and `GET /documents/{document_id}` (tenant + ACL filtered; 404 on non-visible). Mounted in `app/main.py` at `/api/v1/documents`.
- **Tests:** `tests/unit/test_hashing.py` and `tests/integration/test_upload.py` covering MinIO persistence, idempotency, concurrency race handling, multi-tenant isolation, oversize 413, invalid media type 415, unauthorized role 403, broker offline resilience (job stays PENDING), and ACL filtering on list/get.

### P1-T08
- **Contracts:** `app/ingestion/parsers/base.py` defines `Block(page_no, section_path, text)`, `PageBlocks`, `ParsedDocument(pages, page_count)` (+ `.blocks` flat view) and the `Parser` Protocol (`parse(data: bytes) -> ParsedDocument`). `app/ingestion/errors.py` already holds `IngestionError`, `TransientIngestionError`, `PermanentIngestionError`, `CorruptDocument`, `NoExtractableText`, `UnsupportedFileType` (T09 extends it with the error-classification mapping).
- **`PdfParser`:** headings are not emitted as blocks (they only feed `section_path`); heading stack is keyed by font size (larger size = higher level, same/smaller-or-equal sizes pop) and persists across pages; consecutive heading lines of equal size inside one pymupdf block are merged (wrapped titles). The bold heuristic is skipped when most characters on the page are bold. Any exception while opening/reading (incl. password-protected) -> `CorruptDocument`; total extracted chars `< 50` -> `NoExtractableText`. `pymupdf.open` is typed `Any` with a `type: ignore[no-untyped-call]` (pymupdf ships no types).
- **`MarkdownParser`:** decodes with `utf-8-sig` (BOM tolerated); invalid UTF-8 -> `CorruptDocument`. Fenced code blocks are kept intact and `#` lines inside them are not headings. A Markdown file with no body text yields zero blocks (no `NoExtractableText` there); the T09 pipeline must treat "zero chunks" as `NoExtractableText`.
- **`chunk_blocks(blocks, doc_title, target=None, max_=None, overlap=None)`:** `doc_title` is a required second argument (needed for `embedding_input`); `None` falls back to `Settings.CHUNK_*`. Consecutive blocks with the same `section_path` are merged up to `target`; blocks `> max_` are split recursively (`\n\n`, `\n`, `. `, ` `) into pieces of `min(target, max_ - overlap - 1)` with a word-boundary overlap tail from the previous piece (overlap applies only between pieces of one split block, not between merged small blocks). `build_embedding_input(title, section_path, content)` is exported for reuse by P1-T12 and always uses the literal `f"{title} > {section_path}\n{content}"` (empty `section_path` gives `"title > \n..."`).
- **FTS / ID tokens:** default `english` tokenization passes the requirement: `to_tsquery('english','POL-SEC-014')` becomes `'pol-sec' <-> 'pol' <-> 'sec' <-> '014'`, which matches only the `POL-SEC-014` chunk, never `POL-SEC-019`. Therefore the `id_tokens` normalization path is **not wired** into the chunker; `app/ingestion/id_tokens.py` (`extract_ids`, `normalize_id`) exists and is unit-tested only.
- **Tests:** `tests/unit/test_{chunker,pdf_parser,markdown_parser,id_tokens}.py`, `tests/integration/test_fts_id_tokens.py` (seeds `chunks` rows in the throwaway DB and queries `content_tsv`).
