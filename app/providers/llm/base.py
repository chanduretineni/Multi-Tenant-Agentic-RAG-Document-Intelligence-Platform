from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel

SchemaT = TypeVar("SchemaT", bound=BaseModel)

Message = dict[str, str]


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int
    estimated: bool = False


@dataclass(frozen=True)
class LLMDelta:
    """One streamed item: a text piece, or (terminally) the usage with ``text=None``."""

    text: str | None = None
    usage: Usage | None = None


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


@runtime_checkable
class LLMClient(Protocol):
    model_name: str

    async def chat_json(
        self, messages: list[Message], schema: type[SchemaT], *, max_tokens: int
    ) -> tuple[SchemaT, Usage]:
        """JSON-object mode + Pydantic validation + one repair retry (output is untrusted)."""
        ...

    def stream_chat(self, messages: list[Message], *, max_tokens: int) -> AsyncIterator[LLMDelta]:
        """Yield text deltas; the last item carries ``usage``."""
        ...
