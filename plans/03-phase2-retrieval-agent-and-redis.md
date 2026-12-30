# 03 — Phase 2: Hybrid Retrieval, LangGraph Agent with HITL, Redis Layer, Demo Seeder

Prerequisites: Phase 1 verification gate in [`02-phase1-foundation-and-ingestion.md`](02-phase1-foundation-and-ingestion.md) is green. Reference sections: [`01-architecture-and-schema.md`](01-architecture-and-schema.md) (`01 §N`).

**Phase goal:** tenant/role-scoped hybrid retrieval (single SQL, `hnsw.iterative_scan`, RRF, reranker), Redis version-keyed cache and atomic Lua rate limiter, a LangGraph agent persisted in Postgres with a human-approval-gated write tool, SSE streaming with TTFT, deterministic demo corpus, and a guided `scripts/seed_demo.py`.

Rules: one task at a time; run its checks; update `Status`; add notes to "Handoff notes" at the bottom.

---

## P2-T01 — Migration `0004` and models for threads and tickets

- **Intent:** persist chat-thread ownership and the compliance-ticket audit trail with DB-enforced invariants.
- **Expected outcomes:** `alembic upgrade head` adds `chat_threads` and `compliance_tickets` exactly as in `01 §4.1`, including `ck_ticket_review_audit`, `uq_ticket_idem`.
- **Todo:**
  1. `migrations/versions/0004_tickets_and_threads.py` per `01 §4.1` (`chat_threads` first, then `compliance_tickets`, plus `ix_tickets_tenant_status`).
  2. Add ORM models `ChatThread`, `ComplianceTicket` to `app/db/models.py`.
  3. `app/agent/tools/ticket_repo.py`: `TicketRepository` (async, takes `AsyncSession`; reads `tenant_id` from `get_auth_context()` — no tenant argument):
     - `propose(thread_id, draft: TicketDraft, created_by) -> ComplianceTicket` — `INSERT ... ON CONFLICT (tenant_id, idempotency_key) DO NOTHING`, then `SELECT`; `idempotency_key = sha256(f"{tenant}|{thread}|create_compliance_ticket|{canonical_json(draft)}")`; `ticket_ref = "TKT-" + uuid4().hex[:8]`.
     - `get_for_thread(thread_id)`, `get(ticket_id)`.
     - `finalize(ticket_id, decision, reason, reviewed_by) -> (ComplianceTicket, changed: bool)` — `SELECT ... FOR UPDATE`; only transitions from `pending_approval`; sets `status`, `reviewed_by`, `reviewed_at=now()`, `decision_reason`; if already finalized returns `(ticket, False)`.
  4. Tests `tests/integration/test_ticket_repo.py`: propose twice with same draft → one row; different tenant context cannot read/finalize (returns `None` / raises `NotFound`); finalize twice → second is no-op; DB rejects `status='approved'` with `reviewed_by NULL` (CHECK); reject stores `decision_reason`.
- **Relevant context:** `01 §4.1`, `01 §6.5` approve rules 1–5.
- **Verify:** `alembic upgrade head && pytest tests/integration/test_ticket_repo.py -q`.
- **Status:** `[x] done`

## P2-T02 — Reranker and LLM provider interfaces

- **Intent:** swappable reranker and OpenAI-compatible LLM adapters with deterministic mock modes and cost accounting.
- **Expected outcomes:** `build_reranker(settings)` and `build_llm(settings)` return working adapters for every provider value; mock providers need no network and no model downloads.
- **Todo:**
  1. `app/providers/rerank/base.py`: `class Reranker(Protocol)`: `model_name`, `rerank(query: str, passages: list[str]) -> list[float]` (sync, scores aligned to input order) and `async arerank(...)` (via `asyncio.to_thread`).
  2. `cross_encoder.py`: `CrossEncoderReranker` (`sentence_transformers.CrossEncoder(RERANKER_MODEL, device="cpu")`, `predict(pairs, batch_size=16)`, lazy singleton, scores are raw logits); `cohere.py`: `CohereReranker` (`cohere` SDK `rerank` call; model name from `RERANKER_MODEL`; verify current model id against Cohere docs at implementation time; maps API errors to provider error classes); `noop.py` (returns input order scores); `mock.py` (deterministic token-overlap score).
  3. `app/providers/llm/base.py`: `LLMClient(Protocol)`: `async chat_json(messages, schema: type[BaseModel], *, max_tokens) -> tuple[BaseModel, Usage]` (JSON-object mode + Pydantic validation + one repair retry — the portable subset across OpenAI/xAI/Gemini OpenAI-compat endpoints), `async stream_chat(messages, *, max_tokens) -> AsyncIterator[LLMDelta]` where `LLMDelta` has `text: str | None` and a terminal `usage: Usage | None`. `Usage(prompt_tokens, completion_tokens, estimated: bool)`.
  4. `openai_compat.py`: `OpenAICompatLLM` using `openai.AsyncOpenAI(base_url, api_key, timeout, max_retries=2)`; `stream_options={"include_usage": True}`; if the provider omits usage, estimate tokens (`len(text)/4`) and set `estimated=True`.
  5. `mock.py`: `MockLLM` — rule-based `chat_json` (router → `document_qa` by default; decomposition → `[question]`; ticket draft built from the message), `stream_chat` yields a deterministic answer assembled from the first context chunk with a valid `[slug:page]` citation, honoring `MOCK_LLM_TTFT_MS` and `MOCK_LLM_TOKEN_DELAY_MS` (`asyncio.sleep`), returns synthetic `Usage`.
  6. `app/observability/timings.py`: `compute_cost(usage, settings) -> float` using `LLM_PRICE_IN_PER_MTOK/OUT`; `RequestTimings` dataclass (fields from `01 §6.5` `final.metrics`) with `mark_first_token()`, stored in a `ContextVar` so tools and services can add durations.
  7. Tests: `tests/unit/test_mock_llm.py` (stream deterministic, TTFT >= configured), `tests/unit/test_cost.py`, `tests/unit/test_reranker_mock.py`, `tests/integration/test_cross_encoder.py` marked `slow` (real model orders an on-topic passage above an off-topic one), `tests/unit/test_openai_compat_llm.py` using `httpx.MockTransport` (usage fallback estimate; 429 → transient error class).
- **Relevant context:** `01 §3` provider vars, ADR-5 (LLM output untrusted).
- **Verify:** `pytest tests/unit/test_mock_llm.py tests/unit/test_cost.py tests/unit/test_reranker_mock.py tests/unit/test_openai_compat_llm.py -q && pytest -m slow tests/integration/test_cross_encoder.py -q`.
- **Status:** `[x] done`

## P2-T03 — Hybrid retrieval: SQL, repository, service, debug endpoint

- **Intent:** the core security-critical feature: one parameterized SQL that applies ACL inside `WHERE` before scoring, with three evaluation modes.
- **Expected outcomes:** `vector_only`, `hybrid`, `hybrid_rerank` return ranked hits with timings; cross-tenant and cross-role leakage is impossible by construction and proven by tests; `EXPLAIN` evidence is captured.
- **Todo:**
  1. `app/retrieval/schemas.py`: `RetrievalMode` enum, `RetrievalHit`, `RetrievalResult` (hits, timings, cache_hit, mode).
  2. `app/retrieval/sql.py`: `HYBRID_SQL`, `VECTOR_ONLY_SQL`, `SET_SCAN_CONFIG_SQL` exactly as in `01 §8` (constants only; no f-string composition with user data). `build_or_tsquery(query)` in `app/retrieval/query_text.py` with whitelist tokenization.
  3. `app/retrieval/repository.py`: `ChunkRepository(session)` with `async search(mode_sql, qvec, tsq, cand_k, top_n)`; **signature has no `tenant_id`/`roles`**; it calls `get_auth_context()` and passes `tenant_id` and `sorted(roles)` as bind params; first statement in the same transaction is `SELECT set_config('hnsw.iterative_scan','relaxed_order',true), set_config('hnsw.ef_search',:ef,true), set_config('hnsw.max_scan_tuples',:mst,true)`.
  4. `app/retrieval/service.py`: `RetrievalService(embedder, reranker, repo_factory, cache, settings)` with `async search(query, mode, top_k, use_cache) -> RetrievalResult`: normalize query → (cache lookup, added in P2-T04) → `embedder.aembed_query` → repository → for `hybrid_rerank`: fetch `RERANK_CANDIDATES`, `reranker.arerank(query, [h.content ...])`, sort by score, cut `top_k` → records `embed_ms`, `sql_ms`, `rerank_ms`, `total_ms` into `RequestTimings` and the result. `hit.score` = reranker score in rerank mode, else RRF score (vector mode: `1 - cosine distance`).
  5. `app/api/routers/retrieval.py`: `POST /api/v1/retrieval/search` per `01 §6.4` (auth required; rate-limit dependency added in P2-T05).
  6. `scripts/explain_retrieval.py --tenant acme_corp --roles employee --query "..."`: sets `auth_ctx`, runs `EXPLAIN (ANALYZE, BUFFERS)` of `HYBRID_SQL`/`VECTOR_ONLY_SQL` with the same bind parameters and scan settings, prints plans.
  7. Tests (integration, `MockEmbedder`, synthetic chunks inserted directly):
     - `tests/integration/test_acl_isolation.py`: tenants A/B with overlapping roles and identical text; role-restricted doc (`hr_admin` only) invisible to `employee`; for **every mode** and many queries, no returned hit belongs to another tenant or to a document whose `allowed_roles` does not intersect the caller's roles; calling the repository **without** an `AuthContext` raises `Unauthenticated`; tenant switching via ContextVar in the same process does not leak (run A then B).
     - `tests/unit/test_sql_acl_static.py`: string assertions that `HYBRID_SQL` contains `tenant_id = :tenant_id AND c.allowed_roles &&` in **both** candidate CTEs and the final select, and `VECTOR_ONLY_SQL` in its CTE.
     - `tests/unit/test_repository_boundary.py`: AST/grep test that no module except `app/retrieval/sql.py` and `app/retrieval/repository.py` (plus `app/ingestion/pipeline.py` writes, `app/agent/tools/metadata_tool.py` read-only stats, and `scripts/reembed.py`) contains `FROM chunks`; `ChunkRepository.search` signature has no `tenant`/`roles` parameter (inspect signature).
     - `tests/unit/test_tsquery_builder.py`: injection strings (`'; DROP`, `& | ! ( ) :*`, unicode) produce only whitelisted tokens joined by ` | `; empty → handled (FTS CTE skipped, vector-only fallback with `fts_rank = NULL`).
     - `tests/integration/test_filtered_hnsw.py`: one tenant with 20k synthetic vectors and another with 50; query the small tenant with `top_n=10`; with `hnsw.iterative_scan=relaxed_order` returns 10 rows; also asserts that setting `off` returns fewer than 10 on this fixture (demonstrates why the setting matters; skip the negative assertion if pgvector >= 1.0 changes defaults, because the test sets the config explicitly per query).
     - `tests/integration/test_fusion.py`: exact-ID query ranks the ID-bearing chunk first in `hybrid` while `vector_only` does not (use a crafted fixture); RRF math check against a hand-computed example.
- **Relevant context:** `01 §8`, ADR-1, ADR-5.
- **Verify:** `pytest tests/unit/test_sql_acl_static.py tests/unit/test_repository_boundary.py tests/unit/test_tsquery_builder.py tests/integration/test_acl_isolation.py tests/integration/test_filtered_hnsw.py tests/integration/test_fusion.py -q`; `python scripts/explain_retrieval.py ...` and save plan excerpt to `docs/benchmarks.md` later (P3-T07). Look for `Index Scan using ix_chunks_embedding_hnsw` and `Bitmap Index Scan on ix_chunks_content_tsv`; the planner may legitimately choose the tenant btree on tiny tables, so judge plans on the 20k+ fixture.
- **Status:** `[x] done`

## P2-T04 — Redis client and version-keyed cache-aside

- **Intent:** cache retrieval results safely per tenant + role-set with O(1) invalidation.
- **Expected outcomes:** second identical search is served from Redis (`cache_hit=true`); after a document finishes ingesting, the tenant's next search misses and sees new content; different role sets never share entries.
- **Todo:**
  1. `app/cache/redis_client.py`: `get_async_redis(settings)` (`redis.asyncio.from_url(REDIS_CACHE_URL, decode_responses=True, socket_timeout=0.25, socket_connect_timeout=0.25)`) and `get_sync_redis(settings)` for the worker. Short timeouts so Redis trouble degrades fast.
  2. `app/cache/retrieval_cache.py`: `RetrievalCache` with `async get_version(tenant)`, `async get(tenant, roles, mode, k, query)`, `async set(...)`, `build_key(...)` per `01 §5` (`roles_hash`, `normalize_query` from `app/core/hashing.py`); TTL = `CACHE_TTL_SECONDS` × uniform(0.9, 1.1); every Redis exception is caught, logged (`cache_unavailable`) and treated as a miss. Cache stores the serialized `RetrievalResult.hits` (JSON via Pydantic `model_dump_json`).
  3. `app/cache/invalidation.py`: `invalidate_tenant_cache_sync(redis_sync, tenant_id)` → `INCR rag:{tenant}:ver`. Replace the Phase-1 stubs in `app/ingestion/pipeline.py` and `app/worker/reconciler.py` (sweep #5) with this function and stamp `cache_invalidated_at` on success.
  4. Wire into `RetrievalService` (lookup before embedding; `use_cache=false` and `CACHE_ENABLED=false` bypass) and `metadata_tool` for cacheable metrics (`01 §5` stats key, 60 s TTL).
  5. Tests: `tests/integration/test_retrieval_cache.py` — hit/miss sequence; version bump invalidates; role-set isolation (`employee` vs `employee,legal` produce different keys and results); tenant isolation; Redis down (patch client to raise) → request still succeeds with `cache_hit=false`; TTL jitter within ±10%; `tests/integration/test_cache_invalidation_on_ingest.py` — ingest a new doc via `process_job`, assert version key incremented and `cache_invalidated_at` stamped; simulate Redis down during ingest completion → stamp stays `NULL` → reconciler sweep #5 later increments and stamps.
- **Relevant context:** `01 §5`, ADR-3.
- **Verify:** `pytest tests/integration/test_retrieval_cache.py tests/integration/test_cache_invalidation_on_ingest.py -q`; manual: `redis-cli -n 1 --scan --pattern 'rag:acme_corp:*'` after two identical searches shows one result key and the `ver` key; `curl` search twice and compare `cache_hit` and `timings.total_ms`.
- **Status:** `[x] done`

## P2-T05 — Atomic Lua token-bucket rate limiter

- **Intent:** per-tenant, race-free rate limiting returning `429` with `Retry-After`, enforced as a FastAPI dependency.
- **Expected outcomes:** bursts above capacity get `429` with a correct `Retry-After`; concurrent clients cannot exceed capacity; Redis outage fails open (configurable).
- **Todo:**
  1. `app/cache/lua/token_bucket.lua` exactly as in `01 §5.1`.
  2. `app/cache/rate_limiter.py`: `TokenBucketLimiter(redis, settings)`; loads the script once (`register_script`); `async acquire(tenant_id, cost) -> LimitResult(allowed, remaining, retry_after_ms)`; ttl_ms = `ceil(capacity / refill) * 2 * 1000`; Redis errors → return allowed when `RATE_LIMIT_FAIL_OPEN` (log `rate_limiter_unavailable`) else raise `UpstreamUnavailable`.
  3. `app/api/deps.py`: `rate_limit(cost_setting_name)` dependency factory; reads `get_auth_context().tenant_id`, calls `acquire`, sets `X-RateLimit-Remaining` header; on deny raises `RateLimited(retry_after_s=ceil(ms/1000))`, which the exception handler maps to `429` + `Retry-After`. Apply to `POST /documents` (`RATE_COST_UPLOAD`), `POST /retrieval/search` (`RATE_COST_SEARCH`), `POST /chat/stream` (`RATE_COST_CHAT`), `POST /chat/{id}/approve` (`RATE_COST_SEARCH`). Auth runs first, so unauthenticated floods never create buckets.
  4. Tests: `tests/unit/test_lua_script_static.py` (script contains `redis.call('TIME')`, no `os.time`), `tests/integration/test_rate_limiter.py` — sequential: capacity N then deny; refill after sleeping; `retry_after_ms` within 1 ms of expected; **concurrency**: `asyncio.gather` of 200 `acquire(cost=1)` on capacity 50 yields exactly 50 allowed (refill set tiny); tenants have independent buckets; Redis down + fail-open → allowed; fail-closed → `UpstreamUnavailable`; API-level test: loop requests until `429`, assert `Retry-After` header integer >= 1 and body envelope code `rate_limited`.
- **Relevant context:** `01 §5.1`, `01 §3` rate limit vars.
- **Verify:** `pytest tests/unit/test_lua_script_static.py tests/integration/test_rate_limiter.py -q`; manual: `for i in $(seq 1 120); do curl -s -o /dev/null -w "%{http_code} " -X POST localhost:8000/api/v1/retrieval/search -H "Authorization: Bearer $T" -H 'content-type: application/json' -d '{"query":"password","mode":"hybrid"}'; done` shows `429` after the bucket drains; `curl -i` shows `Retry-After`.
- **Status:** `[x] done`

## P2-T06 — Agent schemas and deterministic tools

- **Intent:** the three tools the agent may call, each a plain Python function with Pydantic-validated arguments and server-side scoping.
- **Expected outcomes:** tools can be invoked and unit-tested without an LLM or a graph; no tool accepts `tenant_id` or roles from the model.
- **Todo:**
  1. `app/agent/schemas.py`: `RouteDecision(intent, metric|None, reason)`; `TicketDraft(title: str(<=120), description: str(<=2000), severity: Literal[...], related_doc_slugs: list[str](<=5))` with `extra="forbid"`; `Citation(doc, page)`; `AnswerResult(answer, citations, refused, refusal_reason)` with a validator: not refused ⇒ `len(citations) >= 1`; refused ⇒ `refusal_reason` set.
  2. `app/agent/tools/rag_tool.py`: `async hybrid_rag_retrieval(service, queries: list[str]) -> RagToolResult` — runs `service.search(q, mode=settings.AGENT_RETRIEVAL_MODE, top_k=FINAL_TOP_K)` for each sub-query (<= `MAX_SUBQUERIES`, executed with `asyncio.gather`), merges by `chunk_id` keeping the best score, returns hits sorted by score plus `top_score` and aggregate timings.
  3. `app/agent/tools/metadata_tool.py`: `async tenant_stats(session, metric: StatsMetric)` where `StatsMetric` is an enum: `document_count`, `chunk_count`, `documents_by_type`, `recent_documents`, `ingestion_job_status_counts`. Each metric is a fixed parameterized SQL (**no text-to-SQL**) with `tenant_id` from `AuthContext` and (for document/chunk metrics) `allowed_roles && :roles`; `ingestion_job_status_counts` requires a role in `UPLOAD_ROLES` else raises `Forbidden`; metrics except job counts are cacheable via P2-T04.
  4. `app/agent/tools/ticket_tool.py`: `async propose_ticket(session, thread_id, draft, retrieved_slugs)` — validates `related_doc_slugs ⊆ retrieved_slugs` (the model cannot cite documents the caller cannot see), then `TicketRepository.propose(...)`; `async finalize_ticket(session, ticket_id, decision, reason)` — uses `get_auth_context().sub` as `reviewed_by`, enforces approver roles and the self-approval rule (`01 §6.5` rule 2) **inside the tool**, not only in the router.
  5. Tests: `tests/unit/test_agent_schemas.py`, `tests/integration/test_metadata_tool.py` (counts respect tenant and role ACL; `employee` calling job counts → `Forbidden`; an injected metric string outside the enum is rejected), `tests/integration/test_ticket_tool.py` (related slug not visible to caller → rejected; self-approval blocked; approver role required), `tests/integration/test_rag_tool.py` (dedupe/merge, sub-query cap).
- **Relevant context:** `01 §6.5`, ADR-5.
- **Verify:** `pytest tests/unit/test_agent_schemas.py tests/integration/test_metadata_tool.py tests/integration/test_ticket_tool.py tests/integration/test_rag_tool.py -q`.
- **Status:** `[x] done`

## P2-T07 — LangGraph workflow with `AsyncPostgresSaver` and HITL `interrupt()`

- **Intent:** an explicit, persisted state machine: route → tools → (approval gate → write) or synthesize/validate.
- **Expected outcomes:** document Q&A produces a validated cited answer or a deterministic refusal; actionable queries pause at `await_approval`, survive an API restart, and resume exactly once on approval or rejection.
- **Todo:**
  1. `app/agent/checkpointer.py`: `create_checkpointer_pool(settings)` → `psycopg_pool.AsyncConnectionPool(LANGGRAPH_DATABASE_URL, max_size=10, open=False, kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})`; `AsyncPostgresSaver(pool)`; `async setup()` (idempotent). `scripts/init_checkpointer.py` runs `setup()`; add it to the compose `migrate` service after `alembic upgrade head`. The checkpointer, API and worker all run with `LANGGRAPH_STRICT_MSGPACK=true` (set in P1-T02; exported before `langgraph` is imported, so `app/agent/checkpointer.py` must only be imported after `app.config`). Therefore every value stored in `AgentState` and every `interrupt()` / `Command(resume=...)` payload must be plain `dict/list/str/int/float/bool/None` (no Pydantic models, dataclasses, `UUID` or `datetime` objects; convert with `model_dump(mode="json")` / `str()` at node boundaries).
  2. `app/agent/state.py`: `AgentState(TypedDict, total=False)` with `tenant_id`, `sub`, `thread_id`, `request_id`, `question`, `intent`, `route_source`, `sub_queries`, `metric`, `retrieved` (list of hit dicts), `top_score`, `ticket_id`, `ticket_ref`, `approval`, `answer` (AnswerResult dump), `answer_changed`. **Roles are never persisted**; they are read live from `AuthContext` on every request (so a revoked role cannot be replayed from a checkpoint).
  3. Node wrapper `app/agent/nodes/_common.py::traced_node(name)`: measures duration, emits custom stream events `node_start`/`node_end` via `langgraph.config.get_stream_writer()`, asserts `state["tenant_id"] == get_auth_context().tenant_id` (raises `Forbidden` otherwise), and is the hook P3-T01 uses for Langfuse spans.
  4. `route_query.py`: rules first — regexes for ticket actions (`(create|open|file|raise|log).{0,40}(ticket|compliance)`, `flag .{0,40}policy gap`), metadata (`how many (documents|files|chunks)`, `list .*documents`, `recent(ly)? (uploaded|ingested)`, `ingestion (status|jobs)`) mapped to `StatsMetric`, and a small out-of-scope deny-list (greetings, weather, jokes, poems, general math); otherwise abstain and call `llm.chat_json(RouteDecision)`; `route_source` records `rules` or `llm`. Conditional edges: `document_qa|metadata_lookup → execute_tools`, `actionable_workflow → execute_tools`, `out_of_scope → synthesize_and_validate` (deterministic refusal).
  5. `execute_tools.py`: by intent — `document_qa`: optional decomposition (`llm.chat_json` returning `<= MAX_SUBQUERIES` sub-queries; skipped for short single-clause questions) then `hybrid_rag_retrieval`; `metadata_lookup`: `tenant_stats`; `actionable_workflow`: retrieve evidence for the request, LLM fills `TicketDraft` (`chat_json`), `propose_ticket` (idempotent upsert), set `ticket_id/ticket_ref`. Emits SSE custom events `retrieval` with timings. Conditional edge after node: ticket proposed and `pending_approval` → `await_approval`; ticket already finalized (idempotent re-ask) → `synthesize_and_validate`; else → `synthesize_and_validate`.
  6. `await_approval.py`: **no side effects before `interrupt()`**; `approval = interrupt({"type":"approval_required","ticket_id":...,"ticket_ref":...,"action":"create_compliance_ticket","args":draft})`; stores `approval` in state. `execute_write.py`: `finalize_ticket(...)` with `approval["decision"]/["reason"]`; sets deterministic `answer` message (`"Ticket TKT-… created."` or `"…rejected: <reason>"`); no LLM call after approval.
  7. `synthesize_and_validate.py` (single node, internal stages):
     - Gate (deterministic): for `document_qa`, if `len(retrieved) < REFUSAL_MIN_CHUNKS` or `top_score < REFUSAL_MIN_RERANK_SCORE` → `AnswerResult(refused=True, refusal_reason="insufficient_evidence")` with **no LLM call**. (Initial placeholder thresholds `1`, `-100000`, i.e. disabled; calibrated in P3-T03.)
     - `out_of_scope` → refusal `out_of_scope`.
     - `metadata_lookup` → deterministic templated text from stats result (no LLM).
     - Generation: prompt with chunks labelled `[slug:page]`, instruction to cite every claim as `[slug:page]` and answer exactly `INSUFFICIENT_EVIDENCE` if unsupported; stream via `llm.stream_chat`, forwarding each delta as custom event `token` and recording `ttft`/`llm_ttft` in `RequestTimings`.
     - Validation: regex `\[([a-z0-9][a-z0-9\-]*):(\d+)\]`; each `(slug, page)` must lie within `page_start..page_end` of some retrieved chunk for that slug; build `AnswerResult` (Pydantic). On invalid/missing citations: one non-streamed repair call (`chat_json`) restricted to the allowed citation list; still invalid → refusal `citation_validation_failed`. Sets `answer_changed=True` if the final answer differs from what was streamed. `INSUFFICIENT_EVIDENCE` → refusal `model_declined`.
  8. `app/agent/graph.py`: `build_graph(checkpointer, deps)` → `StateGraph(AgentState)` with nodes `route_query`, `execute_tools`, `await_approval`, `execute_write`, `synthesize_and_validate`; edges per above; `execute_write → END`, `synthesize_and_validate → END`; `graph.compile(checkpointer=checkpointer)`. Dependencies (llm, retrieval service, session factory, settings) injected through a `Deps` object closed over by nodes, **not** through state.
  9. Tests: `tests/unit/test_router_rules.py` (table-driven phrases → intent/metric; ambiguous → abstain), `tests/unit/test_citation_validation.py` (valid, hallucinated slug, out-of-range page, missing citations, repair path with `MockLLM`), `tests/integration/test_agent_graph.py` (real Postgres checkpointer, `MockLLM`, `MockEmbedder`/real embedder on small fixture): Q&A path returns cited answer; low-score gate refuses with zero LLM calls (assert `MockLLM` call counter); actionable path stops at interrupt with `__interrupt__` and ticket `pending_approval`; **restart simulation** — build a second graph instance over the same DB and resume the thread → ticket finalized once; **strict-msgpack round-trip** — with `LANGGRAPH_STRICT_MSGPACK=true` asserted in the test, run the full interrupt → checkpoint read (`aget_state`) → `Command(resume=...)` cycle and a Q&A run with populated `retrieved`/`answer` state, assert no deserialization warning/error is logged and that `AgentState` values contain only JSON-native types (unit helper `assert_json_native(state)`); reject path stores reason; metadata path; out-of-scope path.
- **Relevant context:** `01 §6.5`, `01 §10` item 1, ADR-5. LangGraph facts verified: Postgres checkpointer connections need `autocommit=True` and `row_factory=dict_row`; on resume the interrupted node restarts from its first line, hence the dedicated side-effect-free node.
- **Verify:** `python scripts/init_checkpointer.py && pytest tests/unit/test_router_rules.py tests/unit/test_citation_validation.py tests/integration/test_agent_graph.py -q`; `psql -c "\dt"` shows `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`.
- **Status:** `[x] done`

## P2-T08 — SSE endpoint with node events, tokens and TTFT

- **Intent:** stream agent progress and tokens, recording TTFT separately from total latency.
- **Expected outcomes:** `curl -N` shows ordered events per `01 §6.5`; `final.metrics.ttft_ms < total_ms`; disconnect cancels work; errors surface as an `error` event followed by `done`.
- **Todo:**
  1. `app/agent/streaming.py`: `sse_format(event, data, seq)`; `async def run_graph_sse(request, graph, input, config, timings) -> AsyncIterator[str]`: `graph.astream(input, config, stream_mode=["custom","updates"])`; `custom` chunks (typed `node_start|node_end|retrieval|token|citations`) are forwarded with `seq`/`ts`; on the first `token` call `timings.mark_first_token()`; an `updates` chunk with key `__interrupt__` is translated into `approval_required` (confirm the key against the pinned `langgraph` version; fallback is `await graph.aget_state(config)` and reading `tasks[*].interrupts`); after the stream ends read final state via `aget_state` and emit `final`; heartbeat comment `: ping` every 15 s using `asyncio.wait_for` on the iterator; check `await request.is_disconnected()` each loop and cancel; any exception → `error` event then `done`.
  2. `app/api/routers/chat.py`: `POST /chat/stream` — validate body, create/verify `chat_threads` row (ownership rules in `01 §6.5`), reject if thread is awaiting approval (`409`), set `RequestTimings` start from `request.state.t0` (set in `RequestIdMiddleware` with `time.perf_counter()`), return `StreamingResponse(media_type="text/event-stream", headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})`; `GET /chat/{thread_id}`.
  3. `app/main.py` lifespan: create checkpointer pool + `AsyncPostgresSaver`, build graph once, store in `app.state.graph`; close pool on shutdown.
  4. `scripts/chat_cli.py`: `httpx` streaming SSE client (`--base-url --api-key|--token --thread`), prints events with colors and a final summary line `TTFT=…ms total=…ms tokens=… cost=$…`; subcommand `approve <thread_id> --decision approve|reject --reason ...`.
  5. Tests: `tests/integration/test_sse_stream.py` using `httpx.AsyncClient` with `ASGITransport` + `MockLLM` (`MOCK_LLM_TTFT_MS=50`, token delay 5 ms): event order is `thread, node_start(route_query), node_end, node_start(execute_tools), retrieval, node_end, node_start(synthesize_and_validate), token+, citations, node_end, final, done`; `final.metrics.ttft_ms >= 50` and `< total_ms`; refusal path has `ttft_ms == null`; unauthenticated → `401` JSON (not a stream); mid-stream client disconnect leaves no leaked tasks (assert via `asyncio.all_tasks()` delta) and checkpoint remains readable; LLM exception → `error` + `done`; each event payload has monotonic `seq`.
- **Relevant context:** `01 §6.5` event table, metrics definitions.
- **Verify:** `pytest tests/integration/test_sse_stream.py -q`; `curl -N -X POST localhost:8000/api/v1/chat/stream -H "Authorization: Bearer $T" -H 'content-type: application/json' -d '{"message":"What does POL-SEC-014 require?"}'`; `python scripts/chat_cli.py --token $T "What is the password rotation policy?"`.
- **Status:** `[x] done`

## P2-T09 — Approve endpoint and thread-ownership hardening

- **Intent:** safe, idempotent HITL resume with cross-tenant hijack protection and a full audit trail.
- **Expected outcomes:** approve/reject works once; repeats are idempotent; other-tenant callers get `404`; non-approvers get `403`; audit columns populated.
- **Todo:**
  1. `POST /chat/{thread_id}/approve` in `app/api/routers/chat.py` implementing `01 §6.5` rules 1–5 in order: thread lookup scoped by `tenant_id` (`404`), checkpoint-state tenant assertion, approver-role + self-approval check (via `ticket_tool.finalize_ticket` rules), idempotent replay response, Redis `lock:approve:{thread_id}` (`SET NX EX 30`; Redis unavailable → proceed without lock, correctness still guaranteed by `FOR UPDATE` finalize), resume with `Command(resume={"decision","reason"})`, return ticket JSON. Request model `ApproveRequest(decision: Literal["approve","reject"], reason: str | None = Field(max_length=500))`.
  2. Clear `chat_threads.pending_ticket_id` when finalized; update `last_activity_at`.
  3. Tests `tests/integration/test_approve_flow.py`: happy path approve (`status=approved`, `created_by=alice`, `reviewed_by=bob`, `reviewed_at` set); reject with reason (`decision_reason` stored); **repeat approve** → `200 idempotent_replay=true`, ticket row count stays 1, no second graph resume (assert checkpoint count/`updated_at` unchanged); approve then reject → `409`; **cross-tenant**: Globex legal user approving an Acme thread → `404` (and nothing changes); same-tenant `employee` → `403`; creator self-approve with `ALLOW_SELF_APPROVAL=false` → `403`; concurrent approve (`asyncio.gather` ×5) → exactly one finalization, others `200 replay` or `409 approval_in_progress`; approve for a thread that never interrupted → `409`; tampered state (thread table tenant ≠ checkpoint tenant) → `404`; DB assertion that `ck_ticket_review_audit` holds for all rows.
- **Relevant context:** `01 §6.5`, ADR-5, `01 §4.1` `compliance_tickets`.
- **Verify:** `pytest tests/integration/test_approve_flow.py -q`; manual with two JWTs: create ticket via chat as `alice` (employee) → `approval_required` event with `thread_id`; `curl -X POST .../chat/$TID/approve -d '{"decision":"approve"}'` as `bob` (legal) → `200`; repeat → `idempotent_replay:true`; same call with a Globex token → `404`; `psql -c "SELECT ticket_ref,status,created_by,reviewed_by,decision_reason FROM compliance_tickets;"`.
- **Status:** `[ ] pending`

## P2-T10 — Deterministic demo corpus generator (committed PDFs)

- **Intent:** realistic, role-restricted, multi-page PDFs with distractor clauses that make vector-only retrieval struggle and hybrid_rerank measurably better, generated deterministically and **committed** so CI never regenerates.
- **Expected outcomes:** `data/demo/**.pdf` (10 files, 4–8 pages each) and `data/demo/manifest.json` committed; `python scripts/generate_corpus.py --check` confirms committed files match the generator.
- **Todo:**
  1. `scripts/generate_corpus.py` + content modules `scripts/corpus/acme.py`, `scripts/corpus/globex.py`, `scripts/corpus/render.py`: `reportlab` platypus with `rl_config.invariant = 1`, built-in Helvetica fonts, fixed page size, explicit `PageBreak` per section so facts sit on known pages; headings use consistent sizes (H1 16 pt bold, H2 13 pt bold, body 10.5 pt) so the P1-T08 heading heuristic works; no timestamps or random values (seeded where text variation is needed).
  2. Documents (slug → allowed roles → pages → planted content):

     | Tenant | Slug | allowed_roles | Pages | Planted content |
     |---|---|---|---|---|
     | acme_corp | `acme-information-security-policy` | employee, hr_admin, legal | 6 | `POL-SEC-014` password rotation 90 days, min length 14; `POL-SEC-019` service-account secret rotation 180 days; `POL-SEC-021` MFA for remote access; `POL-SEC-022` disk encryption; near-duplicate wording across IDs |
     | acme_corp | `acme-employee-handbook` | employee, hr_admin, legal | 8 | `POL-HR-007` expense receipts above $75; `POL-HR-008` travel pre-approval above $1,500; PTO, remote work; acronyms (PTO, FSA, EAP) |
     | acme_corp | `acme-compensation-and-disciplinary-policy` | hr_admin | 5 | `POL-HR-031` salary bands; `POL-HR-032` disciplinary steps |
     | acme_corp | `acme-vendor-msa-northwind` | legal | 7 | `MSA-2024-0117`; liability cap, 60-day termination notice, 99.9% SLA, 72-hour breach notice; clause numbers `§9.2`, `§11.4` |
     | acme_corp | `acme-data-retention-and-privacy-policy` | employee, legal | 4 | `POL-PRV-003` financial records 7 years; `POL-PRV-004` log retention 13 months; GDPR Art. 17 handling |
     | globex_inc | `globex-information-security-policy` | employee, hr_admin, legal | 6 | **Same IDs, different values:** `POL-SEC-014` rotation 60 days, min length 12; `POL-SEC-019` 365 days; plus `POL-SEC-030` |
     | globex_inc | `globex-employee-handbook` | employee, hr_admin, legal | 7 | different PTO accrual and expense limits |
     | globex_inc | `globex-compensation-and-disciplinary-policy` | hr_admin | 5 | `POL-HR-031` with different bands (cross-tenant ID collision) |
     | globex_inc | `globex-supplier-agreement-initech` | legal | 8 | `SUP-2023-0442`; different liability and notice terms |
     | globex_inc | `globex-data-retention-and-privacy-policy` | hr_admin, legal | 4 | `POL-PRV-003` 5 years (collision); employees cannot see it |

     Distractor rules: every document includes at least 3 sections whose wording overlaps heavily with a neighbouring clause but with different IDs/thresholds (e.g. "passwords must be rotated every 90 days" vs "service account secrets must be rotated every 180 days"; "must notify within 72 hours" appearing in both breach and vendor contexts), so embedding similarity alone cannot separate them.
  3. The generator writes `data/demo/manifest.json`: per document `{tenant_id, slug, title, filename, allowed_roles, page_count, sha256}` plus a `facts` list `{fact_id, slug, page, anchor}` where `anchor` is the exact substring planted on that page (used by P3-T02 validation).
  4. `--check` mode: regenerate to a temp dir and compare per-file SHA-256 to the manifest; if byte equality proves platform-unstable, compare page count + extracted text hash instead (record this decision in Handoff notes).
  5. Tests: `tests/unit/test_corpus_manifest.py` — every PDF exists, page count in 4..8, SHA-256 matches manifest, each fact anchor is present in the text of its page (via `pymupdf`), cross-tenant ID collisions present (`POL-SEC-014` in both tenants with different thresholds), role sets cover `employee`, `hr_admin`, `legal` in both tenants.
- **Relevant context:** user constraints for corpus; `01 §4.2` ID tokenization; golden dataset schema in P3-T02.
- **Verify:** `python scripts/generate_corpus.py --check && pytest tests/unit/test_corpus_manifest.py -q && git status --short data/demo` (clean after generation).
- **Status:** `[ ] pending`

## P2-T11 — `scripts/seed_demo.py` guided walkthrough

- **Intent:** a 2-minute live demo that proves ingestion → ACL isolation → hybrid RAG streaming → HITL approval, with PASS/FAIL assertions.
- **Expected outcomes:** `python scripts/seed_demo.py --mode mock|live` provisions everything idempotently and exits non-zero if any assertion fails.
- **Todo:**
  1. Provisioning (direct DB via sync session, using the same functions as `create_api_key.py`): tenants `acme_corp`, `globex_inc`; users (API keys, stored in gitignored `.demo_keys.json`, reused on re-run, `--reset` revokes and recreates): acme — `alice` (employee), `bob` (legal), `carol` (hr_admin); globex — `dave` (employee), `erin` (legal), `frank` (hr_admin).
  2. Step 1 *Ingestion*: upload all manifest PDFs through `POST /documents` using an uploader with a role in `UPLOAD_ROLES` and `allowed_roles` from the manifest; poll jobs to `COMPLETED` (timeout with clear error); re-upload one file and assert `duplicate:true`.
  3. Step 2 *ACL isolation*: assertions via `POST /retrieval/search` (`hybrid_rerank`) — `alice` (acme employee) searching "salary band" gets zero hits from `acme-compensation-...`; `carol` (acme hr_admin) does; `dave` (globex employee) searching `POL-SEC-014` receives only Globex content (60 days) and never the Acme value; `bob` (acme legal) can retrieve the MSA, `erin` cannot; response bodies are scanned for forbidden `doc_slug` values.
  4. Step 3 *Hybrid RAG stream*: `alice` asks "What is the password rotation interval required by POL-SEC-014?" over SSE; prints node events, tokens, citations, and `TTFT/total`; asserts a valid `[acme-information-security-policy:N]` citation and the "90" value (mock mode asserts structure only).
  5. Step 4 *HITL*: `alice` asks to open a compliance ticket about a missing contractor password policy → `approval_required`; `erin` (other tenant) attempts approve → `404`; `alice` self-approve attempt → `403`; `bob` approves → ticket `approved`; repeat approve → `idempotent_replay:true`; prints the `compliance_tickets` audit row.
  6. Output: colored step headers, a summary table, total elapsed; flags `--fast` (no pauses), `--base-url`, `--keep` (skip cleanup), and `--only <step>` with steps `ingest`, `acl`, `rag`, `hitl`, `ingest-new-doc` (uploads a small generated Markdown document with unique content, used by the cache-invalidation drill).
  7. `Makefile`: `make seed` → `docker compose up -d` + `python scripts/seed_demo.py --mode mock`.
  8. Test: `tests/integration/test_seed_demo.py` runs the script's step functions in-process against the test stack with `MockLLM`.
- **Relevant context:** `data/demo/manifest.json`, `01 §6`.
- **Verify:** `make seed` finishes < 2 minutes of wall time in mock mode (report actual time), prints all PASS; `LLM_PROVIDER=openai_compat ... python scripts/seed_demo.py --mode live` for the live demo.
- **Status:** `[ ] pending`

## P2-T12 — Phase-2 integration pass

- **Intent:** make sure Phase-2 pieces work together under the real compose stack.
- **Expected outcomes:** end-to-end flow green via API; docs updated.
- **Todo:**
  1. Ensure `docker-compose.yml` `migrate` runs `alembic upgrade head && python scripts/init_checkpointer.py`; `api` healthcheck on `/readyz`.
  2. Add `tests/integration/test_e2e_api.py`: upload demo docs → wait → search in all three modes → chat stream → approve — one test per user journey using real embedder + reranker (marker `slow`) and `MockLLM`.
  3. Update `README.md` quickstart: `make up`, `make seed`, `scripts/chat_cli.py` usage.
- **Status:** `[ ] pending`

---

## Phase 2 Verification Gate (run in order; all must pass before Phase 3)

```bash
# 1. Static + unit + integration
make lint && make typecheck && pytest -m "unit" -q && pytest -m "integration" -q && pytest -m slow -q

# 2. Stack with migrations and checkpoint tables
docker compose up -d --build
docker compose exec postgres psql -U rag -d rag -c "\dt" | grep -E "checkpoints|chat_threads|compliance_tickets"

# 3. Demo provisioning and walkthrough (all steps PASS, exit code 0)
python scripts/generate_corpus.py --check
python scripts/seed_demo.py --mode mock --fast ; echo "exit=$?"

# 4. Retrieval modes and ACL
export A=$(python scripts/issue_token.py --tenant acme_corp --sub alice --roles employee --ttl-minutes 30)
export G=$(python scripts/issue_token.py --tenant globex_inc --sub dave --roles employee --ttl-minutes 30)
for M in vector_only hybrid hybrid_rerank; do
  curl -s -X POST localhost:8000/api/v1/retrieval/search -H "Authorization: Bearer $A" -H 'content-type: application/json' \
    -d "{\"query\":\"POL-SEC-014 password rotation\",\"mode\":\"$M\",\"top_k\":5}" | jq '{mode, cache_hit, timings, top: [.hits[] | {doc_slug, page_start, score}]}'
done
curl -s -X POST localhost:8000/api/v1/retrieval/search -H "Authorization: Bearer $A" -H 'content-type: application/json' \
  -d '{"query":"salary bands","mode":"hybrid","top_k":5}' | jq '[.hits[].doc_slug] | map(select(test("compensation")))'   # []
curl -s -X POST localhost:8000/api/v1/retrieval/search -H "Authorization: Bearer $G" -H 'content-type: application/json' \
  -d '{"query":"POL-SEC-014","mode":"hybrid","top_k":5}' | jq '[.hits[].doc_slug] | unique'                        # only globex-*

# 5. SQL evidence (EXPLAIN ANALYZE) for the hybrid query
python scripts/explain_retrieval.py --tenant acme_corp --roles employee --query "password rotation POL-SEC-014" --mode hybrid
docker compose exec postgres psql -U rag -d rag -c "SHOW hnsw.ef_search;" -c "SELECT extversion FROM pg_extension WHERE extname='vector';"

# 6. Cache behaviour + versioning
curl -s ... search twice            # second: "cache_hit": true, lower total_ms
docker compose exec redis redis-cli -n 1 --scan --pattern 'rag:acme_corp:*'
python scripts/seed_demo.py --mode mock --fast --only ingest-new-doc     # uploads a new doc
docker compose exec redis redis-cli -n 1 GET rag:acme_corp:ver            # incremented; next search cache_hit=false

# 7. Rate limiting (429 + Retry-After)
for i in $(seq 1 150); do curl -s -o /dev/null -w "%{http_code} " -X POST localhost:8000/api/v1/retrieval/search \
  -H "Authorization: Bearer $A" -H 'content-type: application/json' -d '{"query":"x","mode":"hybrid"}'; done; echo
curl -si -X POST localhost:8000/api/v1/retrieval/search -H "Authorization: Bearer $A" -H 'content-type: application/json' \
  -d '{"query":"x","mode":"hybrid"}' | grep -iE "^HTTP|retry-after|x-ratelimit"

# 8. Agent stream with TTFT and HITL
python scripts/chat_cli.py --token $A "What does POL-SEC-014 require for passwords?"
python scripts/chat_cli.py --token $A "Please open a compliance ticket: contractors have no password policy"   # prints thread_id + approval_required
export B=$(python scripts/issue_token.py --tenant acme_corp --sub bob --roles legal --ttl-minutes 30)
python scripts/chat_cli.py approve $TID --token $B --decision approve                  # ticket approved
python scripts/chat_cli.py approve $TID --token $B --decision approve                  # idempotent_replay=true
export E=$(python scripts/issue_token.py --tenant globex_inc --sub erin --roles legal --ttl-minutes 30)
python scripts/chat_cli.py approve $TID --token $E --decision approve                  # 404 (cross-tenant hijack blocked)
docker compose exec postgres psql -U rag -d rag -c "SELECT ticket_ref,status,created_by,reviewed_by,decision_reason FROM compliance_tickets;"
```

Exit criteria: all tests green; ACL isolation tests and the `test_repository_boundary` test pass; seed script exits 0; `final.metrics.ttft_ms` is present and smaller than `total_ms` on streamed answers; approve endpoint cross-tenant attempt returns `404`; repeated approve is idempotent.

## Handoff notes (fill in as tasks complete)

**Environment (all Phase 2 tasks):** run everything from `.venv` (Python 3.12), e.g. `.venv\Scripts\alembic.exe upgrade head`, `.venv\Scripts\python.exe -m pytest ...`, `.venv\Scripts\ruff.exe`, `.venv\Scripts\mypy.exe app`; `make` is not installed. Compose Postgres `5433`, Redis `6380`, MinIO `9000` were already running.

### P2-T01
- **Migration `0004`:** raw DDL like `0001`–`0003`; `chat_threads` then `compliance_tickets` with `uq_ticket_idem`, `uq_ticket_ref`, `ck_ticket_review_audit` (exact names from `01 §4.1`), extra named checks `ck_compliance_tickets_severity` / `ck_compliance_tickets_status`, and `ix_tickets_tenant_status`. `alembic upgrade head` applied to the dev DB (head is now `0004`).
- **Models:** `ChatThread`, `ComplianceTicket` in `app/db/models.py`. The audit check is declared with `sqlalchemy.schema.conv("ck_ticket_review_audit")` so the ORM metadata name is not rewritten by the `ck_<table>_<name>` naming convention. `chat_threads.pending_ticket_id` has no FK (as in `01 §4.1`); there is no composite `(tenant_id, thread_id)` FK, so callers (chat router, P2-T08/T09) must verify thread ownership before `propose`.
- **`app/agent/schemas.py`:** only `TicketDraft` (`extra="forbid"`, title 1..120, description 1..2000, `severity` Literal, `related_doc_slugs` max 5) exists so far; P2-T06 adds the rest of the module.
- **`TicketRepository` (`app/agent/tools/ticket_repo.py`):** no tenant parameter anywhere; `propose` does `INSERT ... ON CONFLICT (tenant_id, idempotency_key) DO NOTHING` + `SELECT`, `finalize` does `SELECT ... FOR UPDATE` then an `UPDATE` (`reviewed_at = now()`), returns `(ticket, changed)` and raises `NotFound` for another tenant's/unknown ticket. **`propose` and `finalize` call `session.commit()`** so the row lock is released immediately; callers must hand in a session whose transaction they do not need to keep open. `get`/`get_for_thread` return `None` outside the tenant. `finalize` takes `decision: Literal["approve","reject"]`. `idempotency_key` helper: `build_idempotency_key(tenant, thread, draft)`; `canonical_json` = sorted keys, compact separators.
- **Tests:** `tests/integration/test_ticket_repo.py` (10): idempotent propose, second draft = second row, cross-tenant get/finalize, finalize twice, reject reason, 5-way concurrent finalize → one winner, unauthenticated, CHECK rejections, `uq_ticket_idem`/index present, `TicketDraft` forbids extras.

### P2-T02
- **Rerankers (`app/providers/rerank/`):** `base.py` (`Reranker` Protocol + `AsyncRerankerMixin.arerank` via `asyncio.to_thread`), `cross_encoder.py` (class-level lazy singleton keyed by `(model, device)`, `CrossEncoder.predict(..., batch_size=16, activation_fn=torch.nn.Identity())` so scores are **raw logits**, can be negative), `cohere.py` (`cohere.ClientV2.rerank(..., top_n=len(passages))`; scores 0..1; `ApiError` 429/5xx and `httpx.HTTPError` → `TransientProviderError`, other → `PermanentProviderError`), `noop.py` (scores `n, n-1, ..., 1` so sorting keeps input order), `mock.py` (fraction of query tokens present in the passage; exact tokens, no stemming).
- **Cohere model id:** verified against docs.cohere.com on 2026-12-30: current ids are `rerank-v5.0-pro` / `rerank-v5.0-fast` (also `rerank-v4.0-*`, `rerank-v3.5`). `CohereReranker` uses `RERANKER_MODEL` verbatim, so set `RERANKER_MODEL=rerank-v5.0-fast` together with `RERANKER_PROVIDER=cohere` (the default value is the HF cross-encoder id). `cohere` is the optional extra and is imported lazily by `build_reranker`.
- **LLM (`app/providers/llm/`):** `base.py` has `Usage(prompt_tokens, completion_tokens, estimated=False)`, `LLMDelta(text=None, usage=None)` (last stream item has `text=None` and `usage` set), `LLMClient` Protocol (`chat_json` generic over the schema type; `stream_chat` is a plain `def` returning `AsyncIterator`), `estimate_tokens` (`len/4`). `OpenAICompatLLM(model_name=, base_url=, api_key=, timeout=60, max_retries=2, http_client=None)`; `chat_json` prepends a system message containing the JSON schema (OpenAI JSON mode needs the word "JSON"), uses `response_format={"type":"json_object"}`, `temperature=0`, one repair round trip (assistant reply + "not valid (...)" user turn), usages summed, then raises the new `InvalidLLMOutput` (subclass of `PermanentProviderError`, in `app/providers/errors.py`). Streaming sends `stream_options={"include_usage": True}`; missing usage → estimated (`estimated=True`). `classify_openai_error` maps 429/5xx/connection/timeout → `TransientProviderError`, other 4xx → `PermanentProviderError`.
- **`MockLLM(ttft_ms, token_delay_ms)`:** counters `json_calls`, `stream_calls`, `calls` (use them for the "zero LLM calls" assertions in P2-T07). `chat_json` dispatches on **schema field names** (no import of agent schemas): `{intent, reason}` → `document_qa` route; `{title, description, severity}` → ticket draft built from the last user message; `sub_queries` or `queries` → `[question]`; anything else raises `InvalidLLMOutput` — P2-T07 must name the decomposition model with one of those fields, and a citation-repair schema will need a new rule in `MockLLM.chat_json`. `stream_chat` answers from the first `[slug:page]` label found in any non-assistant message (text after the label up to end of line, max 200 chars; no label → `INSUFFICIENT_EVIDENCE`); the TTFT/token sleeps are guaranteed minimums (`_sleep_ms` loops until the deadline, because `asyncio.sleep` can wake early on Windows). Usage is synthetic with `estimated=True`.
- **`app/observability/timings.py`:** `compute_cost(usage, settings)`; `RequestTimings` dataclass (`t0`, `ttft_ms`, `llm_ttft_ms`, `embed_ms`, `sql_ms`, `retrieval_ms`, `rerank_ms`, `total_ms`, token counts, `usd_cost`, `cache_hit`) with `mark_first_token()` (first call wins), `add_ms(name, ms)`, `add_usage`, `finish()`, `metrics()` (exactly the `01 §6.5` keys; `ttft_ms` stays `None` for refusals); ContextVar `request_timings` with `start_request_timings(t0=None)` (returns `(timings, token)`) and `get_request_timings()`.
- **Factory:** `app/providers/factory.py` gained `build_reranker(settings)` and `build_llm(settings)` (every provider value; nothing is loaded or fetched at construction).
- **Tests:** unit `test_mock_llm.py`, `test_cost.py`, `test_reranker_mock.py` (also factory coverage), `test_openai_compat_llm.py` (`httpx.MockTransport`, `max_retries=0`); `tests/integration/test_cross_encoder.py` is marked **`slow` only** (not `integration`), so `pytest -m integration` skips it; first run downloaded `cross-encoder/ms-marco-MiniLM-L-6-v2` into the HF cache (~33 s).

### P2-T03
- **SQL (`app/retrieval/sql.py`):** `HYBRID_SQL` is `01 §8` verbatim apart from `CAST(:qvec AS vector)` / `CAST(:roles AS text[])`; `tenant_id = :tenant_id AND c.allowed_roles && ...` appears in both candidate CTEs and the final select. `VECTOR_ONLY_SQL` is the `vec` CTE plus the same ACL on the final select; it also returns `vec_dist`, a single-list `rrf_score` (`1/(RRF_K+rnk)`) and `fts_rank` as `NULL`. Also exported: `SET_SCAN_CONFIG_SQL`, `SEARCH_SQL_ALLOWLIST`, `vector_literal` (pgvector text form, bound as text and cast, so no asyncpg codec is needed), `scan_config_params`, `search_params` (shared with `scripts/explain_retrieval.py`).
- **`build_or_tsquery` (`app/retrieval/query_text.py`):** ASCII whitelist tokens (letters/digits with inner `-`/`_`), case-insensitive dedupe, max 32 tokens of 64 chars, joined by ` | `; no usable token → `""`. A hybrid search with an empty `tsq` runs `VECTOR_ONLY_SQL` (`fts_rank=None`, `score` = single-list RRF). In `vector_only` mode `hit.score = 1 - vec_dist`.
- **`ChunkRepository.search(mode_sql, qvec, tsq, cand_k, top_n)`:** no tenant/roles parameters; `get_auth_context()` is called first (raises `Unauthenticated` before any SQL), `mode_sql` must be one of the two constants (`ValueError` otherwise), and the first statement is `SET_SCAN_CONFIG_SQL` (`set_config(..., true)`, so settings are transaction-local; tested). `HNSW_EF_SEARCH` / `HNSW_MAX_SCAN_TUPLES` come from settings.
- **`RetrievalService`:** `repo_factory_from_sessionmaker(sm)` / `repo_factory_from_session(session)` build the repository. Cache hook for **P2-T04**: the `RetrievalCachePort` Protocol in `service.py` (`get/set(tenant_id, roles, mode, k, query[, hits])`); the router reads the cache from `app.state.retrieval_cache` (currently unset → `None`). Rate-limit hook for **P2-T05**: `SEARCH_DEPENDENCIES` list in `app/api/routers/retrieval.py` (add `Depends(rate_limit(...))` there). `app/main.py` mounts the router under `/api/v1` and puts `app.state.reranker = build_reranker(settings)` in the lifespan (construction loads nothing).
- **Deviation:** `app/providers/startup_checks.py` contains `FROM chunks` (read of `DISTINCT embedding_model`, no search); it is in the `test_repository_boundary` allowlist next to the plan's list (`sql.py`, `repository.py`, `ingestion/pipeline.py`, `agent/tools/metadata_tool.py`, `scripts/reembed.py`). The plan's `metadata_tool.py` is already allowlisted for P2-T06.
- **Tests:** unit `test_sql_acl_static`, `test_repository_boundary`, `test_tsquery_builder`; integration `test_acl_isolation` (every mode × many queries × 6 callers, no-context, tenant switching, HNSW settings are transaction-local, endpoint scoping), `test_fusion` (exact-ID chunk first in `hybrid` but not in `vector_only`, hand-computed RRF), `test_filtered_hnsw`; helper module `tests/integration/retrieval_helpers.py` (`insert_doc`, `text_vec`, `make_service`; `MockEmbedder` vectors are hash-random, so tests craft chunk vectors directly). `test_filtered_hnsw` drops/recreates the HNSW index around a 20k-row bulk load (vectors generated in SQL), and runs the "off vs relaxed_order" comparison in a transaction that drops `ix_chunks_tenant` and sets `enable_seqscan=off` so the planner is forced onto `ix_chunks_embedding_hnsw` (asserted via EXPLAIN); the transaction is rolled back. Result on that fixture: `relaxed_order` returns 10 rows, `off` returns fewer than 10.
- **EXPLAIN:** `python scripts/explain_retrieval.py --tenant acme_corp --roles employee --query "password rotation POL-SEC-014" --mode hybrid` runs and prints `EXPLAIN (ANALYZE, BUFFERS)`. On the dev DB (a handful of `acme_corp` chunks) the planner uses `Index Scan using ix_chunks_tenant` in all three places, as the plan anticipates for tiny tables, so neither `ix_chunks_embedding_hnsw` nor `ix_chunks_content_tsv` appears there; no plan excerpt is recorded here. Capture benchmark-grade plans on a 20k+ corpus for P3-T07.

### P2-T04
- **Clients (`app/cache/redis_client.py`):** `get_async_redis(settings)` / `get_sync_redis(settings)` (`REDIS_CACHE_URL`, `decode_responses=True`, 0.25 s socket + connect timeouts). `redis.asyncio` is imported lazily inside `get_async_redis`, so the worker/ingestion/reconciler import chain (`app.cache.invalidation` → `redis_client`) never loads the asyncio client.
- **`RetrievalCache` (`app/cache/retrieval_cache.py`):** implements `RetrievalCachePort`; `get_version` (raw `GET`, missing → 0, may raise), `build_key(tenant, version, roles, mode, k, query)` → `rag:{tenant}:v{ver}:{roles_sha8}:{mode}:{k}:{qsha16}` (`roles_sha8` = `roles_hash(roles)[:8]`; `qsha16` = sha256 of `normalize_query(q)`), `get`/`set` (hits as `TypeAdapter(list[RetrievalHit])` JSON, TTL `CACHE_TTL_SECONDS × uniform(0.9, 1.1)`), `get_stats`/`set_stats(tenant, roles, metric[, value])` (JSON, 60 s TTL, key `rag:{tenant}:v{ver}:{roles_sha8}:stats:{metric}`; `build_stats_key` is public). Every Redis error in get/set/stats is logged as `cache_unavailable` and treated as a miss / no-op. `set` re-reads the version, so a result computed just before an `INCR` can be stored under the new version for ≤ TTL (bounded staleness per ADR-3).
- **Invalidation (`app/cache/invalidation.py`):** `invalidate_tenant_cache_sync(redis_sync, tenant_id)` (`INCR rag:{tenant}:ver`) plus a convenience `invalidate_tenant_cache(tenant_id)` that opens/closes a short-lived sync client and raises on Redis errors. The Phase-1 stub in `app/ingestion/pipeline.py` is gone; `pipeline`, `reconciler` (sweep #5) and `scripts/reembed.py` now import `invalidate_tenant_cache` from `app.cache.invalidation` (existing test patch targets `app.worker.reconciler.…` / `scripts.reembed.…` still resolve). `cache_invalidated_at` is stamped only after the INCR succeeds.
- **Wiring:** `app/main.py` lifespan sets `app.state.retrieval_cache = RetrievalCache(get_async_redis(settings), settings)` and `aclose()`s the client in the `finally` (the startup checks now sit inside the same `try`, so engine/Redis cleanup also runs if they fail). `RetrievalService` already did lookup-before-embed and the `use_cache=False` / `CACHE_ENABLED=False` bypass from P2-T03; unchanged. **`metadata_tool` wiring is left for P2-T06** (use `app.state.retrieval_cache.get_stats/set_stats`).
- **Tests:** `tests/integration/test_retrieval_cache.py` (9: hit/miss + embed skipped, bypasses, version bump shows new content, role-set and tenant isolation, real dead Redis and raising client, TTL jitter, stats helpers) and `tests/integration/test_cache_invalidation_on_ingest.py` (2: version `INCR` + stamp; Redis down → stamp `NULL` → `reconcile_stale_jobs` increments and stamps). Tests use unique per-test tenant names and delete their `rag:{tenant}:*` keys. Verified with ruff, ruff format, `mypy app`, and the three pytest targets (13 passed); the manual `redis-cli`/`curl` check was not run.

### P2-T05
- **Limiter (`app/cache/rate_limiter.py`):** `TokenBucketLimiter(redis, settings)` registers `app/cache/lua/token_bucket.lua` (verbatim `01 §5.1`) once; `acquire(tenant_id, cost) -> LimitResult(allowed, remaining, retry_after_ms)`; key `rl:{tenant}` (`bucket_key`), `ttl_ms = ceil(capacity/refill)*2*1000`. `RedisError`/`OSError` → allowed (`remaining=capacity`, logged `rate_limiter_unavailable`) when `RATE_LIMIT_FAIL_OPEN`, else `UpstreamUnavailable`. Wired as `app.state.rate_limiter` in the `app/main.py` lifespan, sharing the P2-T04 async Redis client.
- **Dependency (`app/api/deps.py::rate_limit(cost_setting_name)`):** reads the cost from `get_settings()` by name and the tenant from `get_auth_context()`; allowed → sets `X-RateLimit-Remaining` on the injected `Response`; denied → `RateLimited(retry_after_s=max(1, ceil(ms/1000)))` with `X-RateLimit-Remaining` added to the exception headers (headers set on `Response` are dropped when an exception is raised). `app/core/errors.py` already mapped `RateLimited` to `429` + integer `Retry-After` + code `rate_limited`; unchanged. If `app.state.rate_limiter` is missing (lifespan not run, as in existing bare-ASGI tests) the dependency is a no-op.
- **Applied to:** `POST /api/v1/documents` (`RATE_COST_UPLOAD`) and `POST /api/v1/retrieval/search` (`RATE_COST_SEARCH`, via `SEARCH_DEPENDENCIES`). **For P2-T08/P2-T09:** `POST /chat/stream` must use `Depends(rate_limit("RATE_COST_CHAT"))` and `POST /chat/{id}/approve` `Depends(rate_limit("RATE_COST_SEARCH"))`.
- **Tests:** `tests/unit/test_lua_script_static.py` (3) and `tests/integration/test_rate_limiter.py` (9: drain + deny, refill after sleep, `retry_after_ms` vs stored bucket state within 1 ms, TTL, 200-way gather on capacity 50 → exactly 50 allowed, tenant independence, Redis down fail-open / fail-closed, API loop to `429` with `Retry-After`, `X-RateLimit-Remaining` and `rate_limited` envelope, plus no bucket for an unauthenticated request). Tests use unique `rl_*` tenants and delete `rl:{tenant}*`. Verified with ruff, ruff format, `mypy app` and the two pytest targets (12 passed); the manual `curl` loop was not run.

### P2-T06
- **Schemas (`app/agent/schemas.py`):** added `StatsMetric` (`str, Enum`, with a `noqa: UP042`), `RouteDecision`, `Citation`, `AnswerResult` (after-validator: not refused ⇒ ≥1 citation; refused ⇒ non-blank `refusal_reason`). `TicketDraft` is unchanged.
- **New error:** `app.core.errors.ValidationFailed` (`422`, code `validation_error`) is the domain validation error used by the tools (unknown metric, unretrieved slugs, empty queries, unsupported agent mode).
- **`rag_tool.hybrid_rag_retrieval(service, queries, settings) -> RagToolResult`:** blank queries are dropped; none left → `ValidationFailed`. **Over-cap lists are sliced** to the first `MAX_SUBQUERIES` (not raised). Sub-queries run via `asyncio.gather`; hits are merged by `chunk_id` (best score), sorted descending; `top_score` is `None` with no hits. Timings: `embed/sql/rerank` summed, `total_ms` is the wall clock; `cache_hit` is true only if every sub-query hit. **Mode mapping:** `Settings.AGENT_RETRIEVAL_MODE` values `hybrid_rerank`/`hybrid_no_rerank`/`vector_only` map to `RetrievalMode.hybrid_rerank`/`hybrid`/`vector_only`; `fts_only` has no implemented retrieval mode, so it raises `ValidationFailed`.
- **`metadata_tool.tenant_stats(session, metric, settings, cache=None)`:** returns `{"metric": <name>, "value": ...}`. A non-`StatsMetric` argument (even the plain string `"document_count"`) raises `ValidationFailed`. Document/chunk metrics filter `tenant_id = :tenant_id AND allowed_roles && CAST(:roles AS text[])`; `ingestion_job_status_counts` needs a `UPLOAD_ROLES` role (`Forbidden`) and never touches the cache. The other four use `RetrievalCache.get_stats/set_stats`. The session is only read from and never committed. `app.state.retrieval_cache` is passed in by the caller (graph wiring is P2-T07).
- **`ticket_tool`:** `propose_ticket` → `ValidationFailed` if `related_doc_slugs ⊄ retrieved_slugs`, else `TicketRepository.propose(..., created_by=ctx.sub)`. `finalize_ticket` checks the approver role (`Forbidden`), loads via `repo.get` (`NotFound` for missing/other tenant), blocks self-approval unless `ALLOW_SELF_APPROVAL`, then `repo.finalize(..., reviewed_by=ctx.sub)`. A replay on an already-decided ticket returns `(ticket, False)` from the repository.
- **Tests:** `tests/unit/test_agent_schemas.py`, a new signature test in `tests/unit/test_repository_boundary.py` (no tenant/role parameter on the four tools), and integration `test_metadata_tool.py`, `test_ticket_tool.py`, `test_rag_tool.py` (a fake service for dedupe/negative-logit/cap, plus one real-service ACL test). Verified with ruff, ruff format, `mypy app` and the six pytest targets (27 passed).

### P2-T08
- **`app/agent/streaming.py`:** `sse_format(event, data, seq)` produces `event: <name>\ndata: <json>\n\n` with monotonic `seq` and ISO 8601 UTC `ts` in every data payload. `run_graph_sse` starts with `thread` event (`seq=1`), streams `graph.astream(stream_mode=["custom", "updates"])` with a 15s timeout yielding `: ping\n\n` heartbeats when idle. Custom events (`node_start`, `node_end`, `retrieval`, `token`, `citations`) forwarded with incremented `seq`; `timings.mark_first_token()` called on first token. `__interrupt__` mapped to `approval_required` with `approve_url` and triggers `on_interrupt` callback to store `pending_ticket_id`. Non-interrupted stream concludes with `final` (`answer`, `citations`, `refused`, `refusal_reason`, `intent`, `answer_changed`, `metrics`) and `done`. Exceptions yield `error` then `done`.
- **`app/api/routers/chat.py`:** mounted at `/api/v1/chat`. `POST /stream` validated with `RATE_COST_CHAT` rate limit dependency; validates `chat_threads` row or generates new `thread_id`; rejects thread awaiting approval (`409`), missing/other-tenant (`404`), other-user (`403`); returns `StreamingResponse`. `GET /{thread_id}` returns status (`idle` or `awaiting_approval`) and `pending_ticket` if present.
- **`app/main.py`:** lifespan opens checkpointer pool + `AsyncPostgresSaver`, builds graph once with `AgentDeps(llm, retrieval, session_factory, settings, cache)`, binds to `app.state.graph`, and closes pool on shutdown.
- **`scripts/chat_cli.py`:** full httpx streaming client with ANSI color formatting for all SSE event types and metrics summary (`TTFT=...ms total=...ms tokens=... cost=$...`), plus `approve` subcommand for P2-T09.
- **Tests:** `tests/integration/test_sse_stream.py` (6 tests: full event order & monotonic `seq`, TTFT >= 50ms, refusal TTFT is None, HITL actionable ticket flow + 409 conflict, 401 unauthenticated JSON, mid-stream disconnect task cleanup & checkpoint readability, LLM error + done). Verified with ruff, ruff format, `mypy app`, and targeted pytest (7 passed).
