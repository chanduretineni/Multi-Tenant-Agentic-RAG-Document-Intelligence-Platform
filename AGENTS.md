# AGENTS.md — Multi-Tenant Agentic RAG Platform

## Source of Truth
- Architecture, schema, API contracts, and ADRs: `plans/01-architecture-and-schema.md`
- Phase tasks & status tracking: `plans/02-phase1-foundation-and-ingestion.md`, `plans/03-phase2-retrieval-agent-and-redis.md`, `plans/04-phase3-evals-observability-and-deploy.md`

## Non-Negotiable Engineering Boundaries
1. **Sync vs Async Isolation:** `app/db/session_async.py` (`asyncpg`) is ONLY for `app/api`, `app/agent`, `app/retrieval`, and `app/auth`. `app/db/session_sync.py` (`psycopg`) is ONLY for `app/worker`, `app/ingestion`, and `scripts/`. NEVER call `asyncio.run()` inside `app/worker` or `app/ingestion`.
2. **SQL-Level ACL Only:** Only `app/retrieval/repository.py::ChunkRepository` queries `chunks` for search, reading `tenant_id` and `roles` strictly from `app/core/context.py::get_auth_context()`. Never pass `tenant_id`/`roles` as arguments from LLM tools, and never filter permissions in Python after retrieval.
3. **Deterministic Guardrails:** Auth, RBAC, rate limiting, idempotency, refusal thresholds, and write execution live strictly in Python/Redis/SQL—never in prompts.
4. **CPU-Only Torch:** Keep `torch` out of `pyproject.toml`; install CPU wheels from `requirements/torch-cpu.txt` before `pip install -e ".[dev]"`.
5. **Security Defaults:** Pin `HS256` on JWTs with required `exp`, use HMAC-SHA256 (`hmac.compare_digest`) for API keys (never bcrypt), and set `LANGGRAPH_STRICT_MSGPACK=true` for LangGraph checkpointing.
6. **Zero Fake Numbers:** Never invent or estimate benchmark/eval metrics in README or docs.

## Task Execution Protocol
- Work strictly one task ID at a time (e.g., `P1-T01`, then `P1-T02`).
- Run every task's **Verify** command(s) and confirm they pass before moving on.
- Mark the task `[x] done` and record any version pins, deviations, or notes in the file's **Handoff notes** section.
- Do not modify files outside the current task's scope unless fixing a direct blocker.