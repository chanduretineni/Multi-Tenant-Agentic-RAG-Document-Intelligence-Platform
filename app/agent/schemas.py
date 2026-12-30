"""Pydantic schemas for the agent layer (extended in P2-T06)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TicketDraft(BaseModel):
    """LLM-produced (untrusted) compliance-ticket draft; validated before any write."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)
    severity: Literal["low", "medium", "high", "critical"]
    related_doc_slugs: list[str] = Field(default_factory=list, max_length=5)
