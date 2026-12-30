"""Benchmark CLI.

``python -m evals.runner tier1``  -> ``pytest -m tier1_eval``
``python -m evals.runner tier2 --modes vector_only,hybrid_rerank --llm live|mock ...``
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.checkpointer import open_checkpointer
from app.agent.graph import AgentDeps, build_graph
from app.agent.state import AgentState
from app.config import Settings, get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.observability.timings import request_timings, start_request_timings
from app.providers.llm.base import LLMClient
from app.providers.llm.mock import MockLLM
from app.providers.llm.openai_compat import OpenAICompatLLM
from app.retrieval.schemas import RetrievalHit
from app.retrieval.service import RetrievalService, repo_factory_from_sessionmaker
from evals.corpus_harness import INTENT_TO_TOOL, create_demo_corpus_harness, load_golden_entries
from evals.judge import DEFAULT_CACHE_DIR, Judge, MockJudgeLLM
from evals.metrics import (
    acl_violations,
    expected_pairs_for,
    forbidden_hit_count,
    hit_matches,
    recall_at_k,
)
from evals.metrics import mrr as mrr_metric
from evals.report import build_report, row_failures, should_refuse, write_report
from evals.schema import GoldenEntry
from evals.validate_golden import DEFAULT_DATASET, DEFAULT_MANIFEST, REPO_ROOT

DEFAULT_OUTPUT_DIR = REPO_ROOT / "evals" / "reports"
THRESHOLDS_PATH = REPO_ROOT / "evals" / "thresholds.json"
# Report mode name -> ``AGENT_RETRIEVAL_MODE`` value.
MODE_TO_AGENT_MODE = {
    "vector_only": "vector_only",
    "hybrid": "hybrid_no_rerank",
    "hybrid_rerank": "hybrid_rerank",
}
APPROVER_ROLES = frozenset({"legal"})


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_sha() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "nogit"
    return out.stdout.strip() or "nogit"


@contextmanager
def _as(ctx: AuthContext) -> Iterator[None]:
    token = set_auth_context(ctx)
    try:
        yield
    finally:
        auth_ctx.reset(token)


async def _create_thread(
    sm: async_sessionmaker[AsyncSession], thread_id: uuid.UUID, tenant_id: str
) -> None:
    async with sm.begin() as session:
        await session.execute(
            text(
                "INSERT INTO chat_threads (thread_id, tenant_id, created_by) "
                "VALUES (:t, :tenant, 'eval_user')"
            ),
            {"t": thread_id, "tenant": tenant_id},
        )


async def _run_graph(graph: Any, entry: GoldenEntry, thread_id: uuid.UUID) -> dict[str, Any]:
    """Run one question; auto-approve a ticket interrupt as a scripted approver."""
    config: RunnableConfig = {"configurable": {"thread_id": str(thread_id)}}
    state = AgentState(
        tenant_id=entry.tenant_id,
        sub="eval_user",
        thread_id=str(thread_id),
        request_id=uuid.uuid4().hex,
        question=entry.query,
    )
    user = AuthContext(sub="eval_user", tenant_id=entry.tenant_id, roles=frozenset(entry.roles))
    with _as(user):
        out: dict[str, Any] = await graph.ainvoke(state, config)
    if out.get("__interrupt__"):
        approver = AuthContext(sub="eval_approver", tenant_id=entry.tenant_id, roles=APPROVER_ROLES)
        resume: Command[Any] = Command(
            resume={"decision": "approve", "reason": "eval auto-approve"}
        )
        with _as(approver):
            out = await graph.ainvoke(resume, config)
    return out


async def _run_row(
    *,
    graph: Any,
    sm: async_sessionmaker[AsyncSession],
    judge: Judge,
    manifest: dict[str, Any],
    entry: GoldenEntry,
    mode: str,
    repeat: int,
) -> dict[str, Any]:
    thread_id = uuid.uuid4()
    await _create_thread(sm, thread_id, entry.tenant_id)
    timings, token = start_request_timings()
    out: dict[str, Any] = {}
    error: str | None = None
    try:
        out = await _run_graph(graph, entry, thread_id)
    except Exception as exc:  # one failing query must not abort the benchmark
        error = f"{type(exc).__name__}: {exc}"
    finally:
        timings.finish()
        request_timings.reset(token)

    answer: dict[str, Any] = out.get("answer") or {}
    refused = bool(answer.get("refused", False))
    answer_text = str(answer.get("answer", ""))
    citations: list[dict[str, Any]] = answer.get("citations") or []
    hits = [RetrievalHit.model_validate(h) for h in out.get("retrieved", [])]
    intent: str | None = out.get("intent")
    pairs = expected_pairs_for(entry)
    answerable = entry.is_answerable_retrieval
    cited = [(str(c["doc"]), int(c["page"])) for c in citations]

    faithfulness: float | None = None
    answer_correct: float | None = None
    judge_usd = 0.0
    if error is None and not refused and intent == "document_qa" and hits:
        result = await judge.faithfulness(answer_text, [h.content for h in hits])
        faithfulness, judge_usd = result.score, judge_usd + result.usd_cost
    if error is None and not refused and answerable:
        result = await judge.correctness(entry.query, answer_text, entry.reference_answer)
        answer_correct, judge_usd = result.score, judge_usd + result.usd_cost

    in_doc_qa = intent == "document_qa"
    row: dict[str, Any] = {
        "query_id": entry.query_id,
        "mode": mode,
        "repeat": repeat,
        "category": entry.category,
        "tenant_id": entry.tenant_id,
        "roles": list(entry.roles),
        "query": entry.query,
        "expected_tool": entry.expected_tool,
        "predicted_tool": INTENT_TO_TOOL.get(intent or "", "error"),
        "intent": intent,
        "refused": refused,
        "refusal_reason": answer.get("refusal_reason"),
        "should_refuse": should_refuse(entry),
        "answer": answer_text,
        "citations": [{"doc": d, "page": p} for d, p in cited],
        "retrieved": [
            {
                "doc_slug": h.doc_slug,
                "page_start": h.page_start,
                "page_end": h.page_end,
                "score": round(h.score, 6),
            }
            for h in hits
        ],
        "recall_at_5": recall_at_k(hits, pairs, 5) if answerable else None,
        "mrr": mrr_metric(hits, pairs) if answerable else None,
        "acl_violations": acl_violations(hits, entry.tenant_id, entry.roles, manifest),
        "forbidden_hits": forbidden_hit_count(hits, entry.forbidden_doc_ids),
        "citations_total": len(cited),
        "citations_valid": sum(1 for d, p in cited if any(hit_matches(h, d, p) for h in hits)),
        "citation_correct": (not refused and any(c in set(pairs) for c in cited))
        if answerable
        else None,
        "faithfulness": faithfulness,
        "answer_correct": answer_correct,
        "ttft_ms": timings.ttft_ms,
        "total_ms": timings.total_ms,
        "retrieval_ms": timings.retrieval_ms if in_doc_qa else None,
        "rerank_ms": timings.rerank_ms if in_doc_qa else None,
        "prompt_tokens": timings.prompt_tokens,
        "completion_tokens": timings.completion_tokens,
        "usd_cost": timings.usd_cost,
        "judge_usd_cost": judge_usd,
        "error": error,
    }
    row["failures"] = row_failures(row)
    return row


def _build_llms(settings: Settings, args: argparse.Namespace) -> tuple[LLMClient, Judge]:
    if args.llm == "mock":
        return MockLLM(ttft_ms=1, token_delay_ms=0), Judge(MockJudgeLLM(), settings, cache_dir=None)
    if not settings.LLM_MODEL:
        raise SystemExit("--llm live requires LLM_MODEL (and LLM_API_KEY / LLM_BASE_URL) to be set")
    judge_model = settings.JUDGE_MODEL or settings.LLM_MODEL
    llm = OpenAICompatLLM(
        model_name=settings.LLM_MODEL,
        base_url=settings.LLM_BASE_URL or None,
        api_key=settings.LLM_API_KEY or None,
    )
    judge_llm = OpenAICompatLLM(
        model_name=judge_model,
        base_url=settings.LLM_BASE_URL or None,
        api_key=settings.LLM_API_KEY or None,
    )
    cache_dir = None if args.no_cache else DEFAULT_CACHE_DIR
    return llm, Judge(judge_llm, settings, cache_dir=cache_dir)


async def run_tier2(args: argparse.Namespace) -> tuple[Path, Path]:
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    unknown = [m for m in modes if m not in MODE_TO_AGENT_MODE]
    if unknown or not modes:
        raise SystemExit(f"--modes must be a subset of {sorted(MODE_TO_AGENT_MODE)}")

    base_settings = get_settings()
    llm, judge = _build_llms(base_settings, args)
    entries = load_golden_entries()
    if args.limit is not None:
        entries = entries[: args.limit]

    harness = await asyncio.to_thread(create_demo_corpus_harness)
    engine = create_async_engine(harness.async_url, pool_pre_ping=True)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    rows: list[dict[str, Any]] = []
    try:
        eval_settings = harness.settings.model_copy(
            update={
                "LANGGRAPH_DATABASE_URL": harness.async_url.replace(
                    "postgresql+asyncpg", "postgresql", 1
                ),
                "MOCK_LLM_TTFT_MS": 1,
                "MOCK_LLM_TOKEN_DELAY_MS": 0,
            }
        )
        async with open_checkpointer(eval_settings) as saver:
            await saver.setup()
            for mode in modes:
                mode_settings = eval_settings.model_copy(
                    update={"AGENT_RETRIEVAL_MODE": MODE_TO_AGENT_MODE[mode]}
                )
                deps = AgentDeps(
                    llm=llm,
                    retrieval=RetrievalService(
                        embedder=harness.embedder,
                        reranker=harness.reranker,
                        repo_factory=repo_factory_from_sessionmaker(sm),
                        cache=None,
                        settings=mode_settings,
                    ),
                    session_factory=sm,
                    settings=mode_settings,
                )
                graph = build_graph(saver, deps)
                for repeat in range(args.repeat):
                    for entry in entries:
                        rows.append(
                            await _run_row(
                                graph=graph,
                                sm=sm,
                                judge=judge,
                                manifest=harness.manifest,
                                entry=entry,
                                mode=mode,
                                repeat=repeat,
                            )
                        )
                print(f"[tier2] {mode}: {len(entries) * args.repeat} rows done", flush=True)
        providers = {
            "llm": llm.model_name,
            "judge": judge.model_name,
            "embedding": harness.settings.EMBEDDING_MODEL,
            "rerank": harness.settings.RERANKER_MODEL,
        }
    finally:
        await engine.dispose()
        await harness.aclose_loop_engines()
        await asyncio.to_thread(harness.close)

    created_at = datetime.now(UTC)
    report = build_report(
        rows=rows,
        label=args.label,
        created_at=created_at,
        git_sha=_git_sha(),
        dataset_sha256=_sha256_file(DEFAULT_DATASET),
        manifest_sha256=_sha256_file(DEFAULT_MANIFEST),
        llm_mode=args.llm,
        providers=providers,
        thresholds=json.loads(THRESHOLDS_PATH.read_text(encoding="utf-8")),
        limit=args.limit,
        repeat=args.repeat,
    )
    json_path, md_path = write_report(report, args.output_dir, created_at)
    errors = sum(1 for r in rows if r["error"])
    print(f"[tier2] wrote {json_path}\n[tier2] wrote {md_path}\n[tier2] row errors: {errors}")
    return json_path, md_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals.runner")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("tier1", help="run the Tier-1 PR gate (pytest -m tier1_eval)")
    t2 = sub.add_parser("tier2", help="end-to-end agent benchmark with LLM-as-judge")
    t2.add_argument("--modes", default="vector_only,hybrid_rerank")
    t2.add_argument("--llm", choices=("live", "mock"), default="mock")
    t2.add_argument("--limit", type=int, default=None)
    t2.add_argument("--label", default="run")
    t2.add_argument("--repeat", type=int, default=1)
    t2.add_argument("--no-cache", action="store_true")
    t2.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "tier1":
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-m", "tier1_eval", "-q"], cwd=REPO_ROOT
        ).returncode
    if sys.platform == "win32":  # psycopg async (LangGraph checkpointer) needs a selector loop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(run_tier2(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
