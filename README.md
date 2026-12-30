# Multi-Tenant Agentic RAG Platform

Multi-Tenant Agentic RAG & Document Intelligence Platform with hybrid search, deterministic guardrails, and fault-tolerant ingestion.

Status: Phase 2 (retrieval, agent, Redis) — on top of Phase 1 (auth, multi-tenant uploads, Celery ingestion with retries, DLQ and a Beat reconciler): SQL-ACL hybrid retrieval with reranking, a Redis retrieval cache and per-tenant rate limiting, a LangGraph agent streamed over SSE, and human-in-the-loop ticket approval. Evals and deployment arrive in Phase 3 (see `plans/`).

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

`make` is optional (not installed on Windows). Equivalents: `make up` = `docker compose up -d --build`; on a Windows host run Python tools from the venv, e.g. `.venv\Scripts\python.exe scripts\seed_demo.py --mode mock`, `.venv\Scripts\pytest.exe ...`.

### Phase 2: seed the demo and chat

```bash
make seed                    # = docker compose up -d && python scripts/seed_demo.py --mode mock
```

`seed_demo.py` provisions two tenants (`acme_corp`, `globex_inc`) with six users and API keys (written to `.demo_keys.json`, git-ignored), uploads the committed `data/demo/` PDFs, then walks through ingestion, ACL isolation, a cited RAG answer with TTFT, and the ticket approval flow, printing PASS/FAIL per step. Use `--mode live` with an `openai_compat` LLM, `--fast` to skip pauses, `--only <step>` for one step, and `--reset` to rotate the demo keys.

```bash
TOKEN=$(python scripts/issue_token.py --tenant acme_corp --sub alice --roles employee --ttl-minutes 30)
python scripts/chat_cli.py --token $TOKEN "What does POL-SEC-014 require for passwords?"
python scripts/chat_cli.py --token $TOKEN "Please open a compliance ticket: contractors have no password policy"
# prints the thread id and an approval_required event; an approver (not the requester) resolves it:
LEGAL=$(python scripts/issue_token.py --tenant acme_corp --sub bob --roles legal --ttl-minutes 30)
python scripts/chat_cli.py --token $LEGAL approve <thread_id> --decision approve   # or --decision reject --reason "..."
```

`--token`/`--api-key`/`--base-url` are global options and go before the `approve` subcommand. Approving twice answers `idempotent_replay: true`; another tenant's thread answers `404`.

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
pytest -m slow -q            # real embedder + cross-encoder end-to-end API tests (downloads models on first run)
```

Integration tests create a throwaway database on the compose Postgres and use the compose Redis and MinIO.

## CI

GitHub Actions (`.github/workflows/ci.yml`) runs on every pull request and on pushes to `main`. Mark these three jobs as **required status checks** in branch protection:

- `lint-typecheck` — ruff, mypy, golden-dataset validation, corpus check, actionlint
- `tests` — unit, integration (`not slow`) and Tier-1 eval gate against real Postgres/Redis/MinIO with CPU-only torch
- `docker-build` — image build (no push) and a check that the image has no CUDA torch

`.github/workflows/nightly-evals.yml` runs the live Tier-2 benchmark daily (or via `workflow_dispatch` with optional `limit` and `modes`), uploads `evals/reports/*`, and fails on regressions or missing modes versus `evals/reports/baseline.json` when that file exists. It needs the repository secrets `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` and `JUDGE_MODEL`.

## Operations

- **Reliability:** uploads commit the document and a `PENDING` job in one transaction, then enqueue. The Beat reconciler re-enqueues stale `PENDING`/`QUEUED`/`FAILED` jobs, fails jobs whose worker stopped heartbeating, and retries missed cache invalidations. Exhausted or permanent failures land in `dead_letter_jobs` and can be replayed with `POST /api/v1/jobs/{id}/replay`.
- **Switching embedding model or dimension:** see `scripts/reembed.py` (`--dry-run` first).

## Licensing note

`pymupdf` (PDF parsing) is AGPL-3.0 with a commercial license available; the parser sits behind a small `Parser` protocol so it can be swapped.
