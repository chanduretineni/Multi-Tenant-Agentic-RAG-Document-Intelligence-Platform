"""Pydantic schema for one row of ``evals/golden_dataset.jsonl``."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

REFUSE = "__REFUSE__"
TENANTS = ("acme_corp", "globex_inc")
ROLES = ("employee", "hr_admin", "legal")

Category = Literal["factual", "exact_id", "multi_hop", "unanswerable", "acl_blocked"]
Tool = Literal["hybrid_rag_retrieval", "tenant_stats_lookup", "create_compliance_ticket", "none"]


class GoldenEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_id: str = Field(pattern=r"^Q\d{3}$")
    tenant_id: str
    roles: list[str]
    category: Category
    query: str = Field(min_length=1)
    expected_doc_ids: list[str]
    expected_pages: dict[str, list[int]]
    expected_tool: Tool
    reference_answer: str = Field(min_length=1)
    forbidden_doc_ids: list[str] = Field(default_factory=list)
    evidence_anchor: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _check_row(self) -> Self:
        if self.tenant_id not in TENANTS:
            raise ValueError(f"tenant_id must be one of {TENANTS}")
        if not self.roles or not set(self.roles) <= set(ROLES):
            raise ValueError(f"roles must be a non-empty subset of {ROLES}")
        if not set(self.expected_pages) <= set(self.expected_doc_ids):
            raise ValueError("expected_pages keys must be a subset of expected_doc_ids")
        if any(p < 1 for pages in self.expected_pages.values() for p in pages):
            raise ValueError("expected_pages are 1-based")
        if self.category == "acl_blocked" and not self.forbidden_doc_ids:
            raise ValueError("acl_blocked rows require non-empty forbidden_doc_ids")
        if self.is_answerable_retrieval and not self.evidence_anchor:
            raise ValueError("answerable retrieval rows require evidence_anchor")
        return self

    @property
    def is_answerable_retrieval(self) -> bool:
        """Factual / exact-id / multi-hop rows answered from documents."""
        return (
            self.category in ("factual", "exact_id", "multi_hop")
            and self.expected_tool == "hybrid_rag_retrieval"
        )
