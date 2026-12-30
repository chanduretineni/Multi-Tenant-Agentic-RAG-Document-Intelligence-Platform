"""Deterministic answer texts and the standard ``state["answer"]`` dict."""

from __future__ import annotations

from typing import Any

REFUSAL_MESSAGES = {
    "insufficient_evidence": (
        "I could not find enough evidence in the documents available to you to answer that."
    ),
    "model_declined": (
        "I could not find enough evidence in the documents available to you to answer that."
    ),
    "out_of_scope": (
        "That is outside what I can help with. I answer questions about your organization's "
        "documents, document statistics, and compliance tickets."
    ),
    "citation_validation_failed": (
        "I could not produce an answer whose citations could be verified against the sources."
    ),
}


def plain_answer(text: str) -> dict[str, Any]:
    """Deterministic (non-RAG) answer: no citations required."""
    return {"answer": text, "citations": [], "refused": False, "refusal_reason": None}


def refusal(reason: str) -> dict[str, Any]:
    return {
        "answer": REFUSAL_MESSAGES[reason],
        "citations": [],
        "refused": True,
        "refusal_reason": reason,
    }


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def render_stats(stats: dict[str, Any]) -> str:
    metric, value = stats["metric"], stats["value"]
    if metric == "document_count":
        return f"You can access {_count(value, 'document')}."
    if metric == "chunk_count":
        return f"{_count(value, 'searchable chunk')} are available to you."
    if metric == "documents_by_type":
        if not value:
            return "There are no documents available to you."
        return "Documents by type: " + ", ".join(f"{k}: {v}" for k, v in value.items()) + "."
    if metric == "recent_documents":
        if not value:
            return "There are no documents available to you."
        lines = [f"- {d['title']} ({d['slug']}), added {d['created_at']}" for d in value]
        return "Most recent documents:\n" + "\n".join(lines)
    if metric == "ingestion_job_status_counts":
        if not value:
            return "There are no ingestion jobs."
        return "Ingestion jobs by status: " + ", ".join(f"{k}: {v}" for k, v in value.items()) + "."
    raise ValueError(f"Unknown stats metric {metric!r}")
