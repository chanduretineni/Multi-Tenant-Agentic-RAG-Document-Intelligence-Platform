# Multi-Tenant Agentic RAG Platform

Multi-Tenant Agentic RAG & Document Intelligence Platform with hybrid search, deterministic guardrails, and fault-tolerant ingestion.

Status: Phase 1 (foundation and ingestion) — auth, multi-tenant document upload, a sync Celery ingestion pipeline with retries, DLQ and a Beat reconciler, and health endpoints. Retrieval, the agent and evals arrive in later phases (see `plans/`).

## Quickstart

Prerequisites: Docker with Compose v2, Python 3.12, and `curl`. `make` is optional; every target below is a thin wrapper over the printed command.

```bash
# 1. Configure (set JWT_SECRET and API_KEY_HMAC_SECRET to your own values, >= 32 chars each)
cp .env.example .env

# 2. Bring up the full stack: postgres (pgvector), redis, minio, migrate (alembic), api, worker, beat
make up                      # = docker compose up -d --build
docker compose ps            # migrate exits 0; api becomes healthy
curl localhost:8000/healthz  # liveness: always 200
curl localhost:8000/readyz   # readiness: Postgres, Redis, S3 bucket, startup checks (503 lists failing parts)
```

### Smoke test

With the stack running and the Python environment installed (see below):

```bash
make smoke                   # = bash scripts/smoke_phase1.sh
```

It checks health, rejects an unauthenticated call, issues a JWT, uploads `tests/fixtures/sample_policy.pdf`, polls the job until `COMPLETED`, lists documents, and verifies that a duplicate upload is idempotent. Tenants must exist before they can upload; the script creates its tenant (`SMOKE_TENANT`, default `acme_corp`) if missing.

### Manual API calls

```bash
TOKEN=$(python scripts/issue_token.py --tenant acme_corp --sub alice --roles hr_admin --ttl-minutes 30)
curl -s -X POST localhost:8000/api/v1/documents -H "Authorization: Bearer $TOKEN" \
  -F file=@tests/fixtures/sample_policy.pdf -F allowed_roles=employee,hr_admin
curl -s localhost:8000/api/v1/jobs/<job_id> -H "Authorization: Bearer $TOKEN"
curl -s -X POST localhost:8000/api/v1/jobs/<job_id>/replay -H "Authorization: Bearer $TOKEN"   # DLQ jobs only
```

API keys (`X-API-Key`) are created with `python scripts/create_api_key.py`.

## Development on the host

The compose app containers and host processes both use port 8000, so start only the infrastructure when running the app from your own shell:

```bash
make infra                   # postgres, redis, minio, minio-init only
python -m venv .venv         # Python 3.12; then activate it
make install                 # CPU-only torch first, then: pip install -e ".[dev]"
make migrate                 # alembic upgrade head
make dev-api                 # uvicorn on :8000   (separate terminals)
make dev-worker              # celery worker, queue "ingestion"
make dev-beat                # celery beat: reconcile_stale_jobs every RECONCILER_INTERVAL_S
```

Host URLs in `.env.example` point at the published ports (Postgres `5433`, Redis `6380`, MinIO `9000`); the containers get in-network URLs from `docker-compose.yml`.

## Tests and checks

```bash
make lint                    # ruff check . && ruff format --check .
make typecheck               # mypy app
make test-unit               # pytest -m unit -q
make test-int                # pytest -m "integration and not slow" -q  (needs `make infra`)
make test-all                # unit, then integration
```

Integration tests create a throwaway database on the compose Postgres and use the compose Redis and MinIO.

## Operations

- **Reliability:** uploads commit the document and a `PENDING` job in one transaction, then enqueue. The Beat reconciler re-enqueues stale `PENDING`/`QUEUED`/`FAILED` jobs, fails jobs whose worker stopped heartbeating, and retries missed cache invalidations. Exhausted or permanent failures land in `dead_letter_jobs` and can be replayed with `POST /api/v1/jobs/{id}/replay`.
- **Switching embedding model or dimension:** see `scripts/reembed.py` (`--dry-run` first).

## Licensing note

`pymupdf` (PDF parsing) is AGPL-3.0 with a commercial license available; the parser sits behind a small `Parser` protocol so it can be swapped.
