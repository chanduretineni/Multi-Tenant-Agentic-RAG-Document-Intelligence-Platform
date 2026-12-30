"""Pydantic schemas for the agent layer."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StatsMetric(str, Enum):  # noqa: UP042 - plan mandates (str, Enum)
    document_count = "document_count"
    chunk_count = "chunk_count"
    documents_by_type = "documents_by_type"
    recent_documents = "recent_documents"
    ingestion_job_status_counts = "ingestion_job_status_counts"


class RouteDecision(BaseModel):
    intent: str
    metric: StatsMetric | None = None
    reason: str


class TicketDraft(BaseModel):
    """LLM-produced (untrusted) compliance-ticket draft; validated before any write."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)
    severity: Literal["low", "medium", "high", "critical"]
    related_doc_slugs: list[str] = Field(default_factory=list, max_length=5)


class SubQueries(BaseModel):
    """LLM query decomposition (untrusted; capped by ``MAX_SUBQUERIES`` in the tool)."""

    sub_queries: list[str]


class RepairedAnswer(BaseModel):
    """LLM re-statement of an answer restricted to the allowed ``[slug:page]`` citations."""

    answer: str


class Citation(BaseModel):
    doc: str
    page: int


class AnswerResult(BaseModel):
    answer: str
    citations: list[Citation]
    refused: bool
    refusal_reason: str | None = None

    @model_validator(mode="after")
    def _check_refusal_and_citations(self) -> AnswerResult:
        if self.refused:
            if not (self.refusal_reason or "").strip():
                raise ValueError("refused answers require a non-empty refusal_reason")
        elif len(self.citations) < 1:
            raise ValueError("non-refused answers require at least one citation")
        return self
