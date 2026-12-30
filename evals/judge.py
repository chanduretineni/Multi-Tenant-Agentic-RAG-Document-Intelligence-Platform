"""LLM-as-judge for Tier-2 evals: faithfulness (claim support) and answer correctness.

Live mode wraps any ``LLMClient`` (``OpenAICompatLLM`` retries one malformed JSON reply inside
``chat_json``); mock mode uses :class:`MockJudgeLLM`, a deterministic lexical judge with no
network calls. Verdicts are cached on disk by ``sha256(f"{model}|{prompt}")``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.observability.timings import compute_cost
from app.providers.errors import InvalidLLMOutput
from app.providers.llm.base import Message, SchemaT, Usage, estimate_tokens


class JudgeBackend(Protocol):
    """The slice of ``LLMClient`` the judge needs (also satisfied by :class:`MockJudgeLLM`)."""

    model_name: str

    async def chat_json(
        self, messages: list[Message], schema: type[SchemaT], *, max_tokens: int
    ) -> tuple[SchemaT, Usage]: ...


DEFAULT_CACHE_DIR = Path(__file__).resolve().parent / ".cache"

_FAITHFULNESS_SYSTEM = (
    "You are a strict fact-checking judge. Split the ANSWER into atomic factual claims "
    "(ignore citation labels such as [slug:3]) and mark a claim supported only if the SOURCES "
    "directly support it. Judge against the SOURCES only, never your own knowledge. Reply with "
    'JSON: {"claims": [{"text": "<claim>", "supported": true|false}]}.'
)
_CORRECTNESS_SYSTEM = (
    "You are a strict grader. Decide whether the ANSWER states the same essential facts as the "
    "REFERENCE answer for the QUESTION (wording may differ; missing or contradicting key facts "
    'is incorrect). Reply with JSON: {"correct": true|false}.'
)


class JudgedClaim(BaseModel):
    text: str
    supported: bool


class FaithfulnessVerdict(BaseModel):
    claims: list[JudgedClaim]


class CorrectnessVerdict(BaseModel):
    correct: bool


@dataclass(frozen=True)
class JudgeResult:
    """One judge call. ``score`` is ``None`` when the verdict is not scorable."""

    score: float | None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usd_cost: float = 0.0
    cached: bool = False


def faithfulness_prompt(answer: str, chunks: Sequence[str]) -> list[Message]:
    sources = "\n---\n".join(chunks)
    return [
        {"role": "system", "content": _FAITHFULNESS_SYSTEM},
        {
            "role": "user",
            "content": f"<answer>\n{answer}\n</answer>\n<sources>\n{sources}\n</sources>",
        },
    ]


def correctness_prompt(question: str, answer: str, reference: str) -> list[Message]:
    return [
        {"role": "system", "content": _CORRECTNESS_SYSTEM},
        {
            "role": "user",
            "content": (
                f"<question>\n{question}\n</question>\n<reference>\n{reference}\n</reference>\n"
                f"<answer>\n{answer}\n</answer>"
            ),
        },
    ]


def faithfulness_score(verdict: FaithfulnessVerdict) -> float | None:
    """``supported / total``; ``None`` (not scorable) when the judge returned no claims."""
    total = len(verdict.claims)
    if total == 0:
        return None
    return sum(1 for c in verdict.claims if c.supported) / total


class Judge:
    """Cached judge over an ``LLMClient``; keeps cumulative token usage and USD cost."""

    def __init__(self, llm: JudgeBackend, settings: Settings, *, cache_dir: Path | None) -> None:
        self._llm = llm
        self._settings = settings
        self._cache_dir = cache_dir
        self.model_name = llm.model_name
        self.calls = 0
        self.cache_hits = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.usd_cost = 0.0

    def _key(self, messages: list[Message], schema: type[BaseModel]) -> str:
        prompt = json.dumps([schema.__name__, messages], sort_keys=True)
        return hashlib.sha256(f"{self.model_name}|{prompt}".encode()).hexdigest()

    def _read_cache(self, key: str, schema: type[SchemaT]) -> tuple[SchemaT, Usage] | None:
        if self._cache_dir is None:
            return None
        path = self._cache_dir / f"{key}.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            usage = Usage(int(raw["prompt_tokens"]), int(raw["completion_tokens"]))
            return schema.model_validate(raw["verdict"]), usage
        except (OSError, ValueError, KeyError, TypeError, ValidationError):
            return None

    def _write_cache(self, key: str, verdict: BaseModel, usage: Usage) -> None:
        if self._cache_dir is None:
            return
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "verdict": verdict.model_dump(mode="json"),
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
        }
        (self._cache_dir / f"{key}.json").write_text(json.dumps(payload), encoding="utf-8")

    async def _ask(
        self, messages: list[Message], schema: type[SchemaT], max_tokens: int
    ) -> tuple[SchemaT, JudgeResult] | None:
        """Verdict + accounting, or ``None`` when the judge output is invalid after its retry."""
        key = self._key(messages, schema)
        hit = self._read_cache(key, schema)
        cached = hit is not None
        if hit is None:
            try:
                verdict, usage = await self._llm.chat_json(messages, schema, max_tokens=max_tokens)
            except InvalidLLMOutput:
                return None
            self._write_cache(key, verdict, usage)
        else:
            verdict, usage = hit
            self.cache_hits += 1
        cost = compute_cost(usage, self._settings)
        self.calls += 1
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.usd_cost += cost
        info = JudgeResult(
            score=None,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            usd_cost=cost,
            cached=cached,
        )
        return verdict, info

    async def faithfulness(self, answer: str, chunks: Sequence[str]) -> JudgeResult:
        """Share of the answer's claims supported by *chunks* (the retrieved evidence only)."""
        out = await self._ask(faithfulness_prompt(answer, chunks), FaithfulnessVerdict, 1024)
        if out is None:
            return JudgeResult(score=None)
        verdict, info = out
        return JudgeResult(
            score=faithfulness_score(verdict),
            prompt_tokens=info.prompt_tokens,
            completion_tokens=info.completion_tokens,
            usd_cost=info.usd_cost,
            cached=info.cached,
        )

    async def correctness(self, question: str, answer: str, reference: str) -> JudgeResult:
        """1.0 when the answer matches the reference answer, else 0.0."""
        out = await self._ask(
            correctness_prompt(question, answer, reference), CorrectnessVerdict, 128
        )
        if out is None:
            return JudgeResult(score=None)
        verdict, info = out
        return JudgeResult(
            score=1.0 if verdict.correct else 0.0,
            prompt_tokens=info.prompt_tokens,
            completion_tokens=info.completion_tokens,
            usd_cost=info.usd_cost,
            cached=info.cached,
        )


_TAG = r"<{0}>\n(.*?)\n</{0}>"
_CITATION_LABEL = re.compile(r"\[[^\]]*\]")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_WORD = re.compile(r"[a-z0-9][a-z0-9\-§.]*[a-z0-9]|[a-z0-9]")


def _section(text: str, tag: str) -> str:
    match = re.search(_TAG.format(tag), text, flags=re.DOTALL)
    return match.group(1) if match else ""


def _content_words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) > 3}


class MockJudgeLLM:
    """Deterministic lexical judge (no network): word overlap with the sources / reference."""

    model_name = "mock-judge"

    async def chat_json(
        self, messages: list[Message], schema: type[SchemaT], *, max_tokens: int
    ) -> tuple[SchemaT, Usage]:
        user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        payload: dict[str, object]
        if "claims" in schema.model_fields:
            source_words = _content_words(_section(user, "sources"))
            answer = _CITATION_LABEL.sub("", _section(user, "answer"))
            claims = []
            for sentence in _SENTENCE_SPLIT.split(answer.strip()):
                words = _content_words(sentence)
                if words:
                    supported = len(words & source_words) / len(words) >= 0.6
                    claims.append({"text": sentence, "supported": supported})
            payload = {"claims": claims}
        elif "correct" in schema.model_fields:
            reference = _content_words(_section(user, "reference"))
            answer_words = _content_words(_CITATION_LABEL.sub("", _section(user, "answer")))
            overlap = len(reference & answer_words) / len(reference) if reference else 0.0
            payload = {"correct": overlap >= 0.5}
        else:
            raise InvalidLLMOutput(f"MockJudgeLLM has no rule for schema {schema.__name__}")
        prompt_tokens = sum(estimate_tokens(m.get("content", "")) for m in messages)
        usage = Usage(prompt_tokens, estimate_tokens(json.dumps(payload)), estimated=True)
        return schema.model_validate(payload), usage
