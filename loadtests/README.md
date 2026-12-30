# Load Testing Guide

This directory contains the Locust suite ([`locustfile.py`](locustfile.py) and [`helpers.py`](helpers.py)) for benchmarking retrieval throughput, HNSW index behavior, Redis version-keyed cache-aside, token-bucket rate limiting, and live SSE Time-To-First-Token (TTFT).

---

## 1. Start the Load-Test Stack

`docker-compose.loadtest.yml` overrides `api` and `worker` to use `mock` providers, `API_WORKERS=2`, `REFUSAL_MIN_RERANK_SCORE=-100000.0`, and high rate-limit ceilings (`1,000,000`) so S0/S1/S2 measure Postgres + Redis + FastAPI overhead cleanly.

**Bash:**
```bash
docker compose -f docker-compose.yml -f docker-compose.loadtest.yml up -d --build
```

**PowerShell:**
```powershell
docker compose -f docker-compose.yml -f docker-compose.loadtest.yml up -d --build
```

---

## 2. Load the 200k-Chunk Synthetic Corpus

Creates 20 tenants (`load_t01..load_t20`) with 10,000 chunks each (200,000 total) via `psycopg` `COPY`, then builds `ix_chunks_embedding_hnsw`:

**Bash:**
```bash
python scripts/load_synthetic_corpus.py --tenants 20 --chunks-per-tenant 10000
```

**PowerShell:**
```powershell
.venv\Scripts\python.exe scripts/load_synthetic_corpus.py --tenants 20 --chunks-per-tenant 10000
```

To remove all `load_t*` rows after benchmarking:
```bash
python scripts/load_synthetic_corpus.py --cleanup
```

---

## 3. Run Scenarios S0, S1, and S2

### S0 — No HNSW Index, No Redis Cache
```bash
python scripts/bench_toggle.py --hnsw off --flush-cache
CACHE_ENABLED=false docker compose -f docker-compose.yml -f docker-compose.loadtest.yml up -d --force-recreate --no-deps api
locust -f loadtests/locustfile.py --headless -u 50 -r 10 -t 2m --host http://localhost:8000 --csv evals/reports/load/s0 --only-summary
```

### S1 — HNSW Index On, No Redis Cache
```bash
python scripts/bench_toggle.py --hnsw on
CACHE_ENABLED=false docker compose -f docker-compose.yml -f docker-compose.loadtest.yml up -d --force-recreate --no-deps api
locust -f loadtests/locustfile.py --headless -u 50 -r 10 -t 2m --host http://localhost:8000 --csv evals/reports/load/s1 --only-summary
```

### S2 — HNSW Index On + Redis Cache-Aside
```bash
python scripts/bench_toggle.py --flush-cache
CACHE_ENABLED=true docker compose -f docker-compose.yml -f docker-compose.loadtest.yml up -d --force-recreate --no-deps api
locust -f loadtests/locustfile.py --headless -u 50 -r 10 -t 2m --host http://localhost:8000 --csv evals/reports/load/s2 --only-summary
```

**PowerShell note:** Set `CACHE_ENABLED` before invoking `docker compose`:
```powershell
$env:CACHE_ENABLED = "false"; docker compose -f docker-compose.yml -f docker-compose.loadtest.yml up -d --force-recreate --no-deps api
```

---

## 4. Summarize Results

```bash
python scripts/summarize_locust.py evals/reports/load/s0_stats.csv evals/reports/load/s1_stats.csv evals/reports/load/s2_stats.csv
```

---

## 5. Rate-Limit Probe & `EXPLAIN` Evidence

To verify HTTP `429` + `Retry-After` enforcement (uses `RateLimitProbeUser` against a tight bucket):
```bash
LOADTEST_RATE_LIMIT_CAPACITY=10 LOADTEST_RATE_LIMIT_REFILL_PER_SEC=1 \
  docker compose -f docker-compose.yml -f docker-compose.loadtest.yml up -d --force-recreate --no-deps api
locust -f loadtests/locustfile.py --headless -u 5 -r 5 -t 30s --tags ratelimit --host http://localhost:8000
```

To capture `EXPLAIN (ANALYZE, BUFFERS)` for `load_t01`:
```bash
python scripts/explain_retrieval.py --tenant load_t01 --roles employee --query "retention policy" --mode vector_only
```

---

## 6. Live SSE TTFT (`LOADTEST_MODE=live`)

Runs `ChatUser` only against a live `openai_compat` LLM configured in `.env` (bring up the standard `docker-compose.yml` stack with `LLM_PROVIDER=openai_compat`):

**Bash:**
```bash
LOADTEST_MODE=live locust -f loadtests/locustfile.py --headless -u 10 -r 2 -t 3m --host http://localhost:8000 --csv evals/reports/load/live_u10
```

**PowerShell:**
```powershell
$env:LOADTEST_MODE = "live"; .venv\Scripts\locust.exe -f loadtests/locustfile.py --headless -u 10 -r 2 -t 3m --host http://localhost:8000 --csv evals/reports/load/live_u10
```
