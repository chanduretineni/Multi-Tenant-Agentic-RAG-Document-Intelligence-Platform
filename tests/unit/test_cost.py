from __future__ import annotations

import time

import pytest

from app.config import get_settings
from app.observability.timings import (
    RequestTimings,
    compute_cost,
    get_request_timings,
    request_timings,
    start_request_timings,
)
from app.providers.llm.base import Usage

pytestmark = pytest.mark.unit


def test_compute_cost_uses_per_million_prices() -> None:
    settings = get_settings().model_copy(
        update={"LLM_PRICE_IN_PER_MTOK": 2.0, "LLM_PRICE_OUT_PER_MTOK": 10.0}
    )
    cost = compute_cost(Usage(prompt_tokens=500_000, completion_tokens=100_000), settings)
    assert cost == pytest.approx(1.0 + 1.0)


def test_compute_cost_zero_by_default_prices() -> None:
    settings = get_settings().model_copy(
        update={"LLM_PRICE_IN_PER_MTOK": 0.0, "LLM_PRICE_OUT_PER_MTOK": 0.0}
    )
    assert compute_cost(Usage(1000, 1000, estimated=True), settings) == 0.0


def test_mark_first_token_records_once() -> None:
    timings = RequestTimings()
    assert timings.ttft_ms is None
    time.sleep(0.01)
    first = timings.mark_first_token()
    time.sleep(0.01)
    assert timings.mark_first_token() == first
    assert first >= 10
    timings.finish()
    assert timings.total_ms is not None and timings.total_ms > first


def test_metrics_dict_has_contract_keys_and_null_ttft_for_refusals() -> None:
    timings = RequestTimings()
    timings.add_ms("rerank_ms", 3.0)
    timings.add_ms("rerank_ms", 4.0)
    settings = get_settings().model_copy(
        update={"LLM_PRICE_IN_PER_MTOK": 1.0, "LLM_PRICE_OUT_PER_MTOK": 1.0}
    )
    timings.add_usage(Usage(1_000_000, 0), settings)
    metrics = timings.metrics()
    assert set(metrics) == {
        "ttft_ms",
        "llm_ttft_ms",
        "retrieval_ms",
        "rerank_ms",
        "total_ms",
        "prompt_tokens",
        "completion_tokens",
        "usd_cost",
        "cache_hit",
    }
    assert metrics["ttft_ms"] is None
    assert metrics["rerank_ms"] == 7.0
    assert metrics["usd_cost"] == pytest.approx(1.0)


def test_timings_contextvar_roundtrip() -> None:
    assert get_request_timings() is None
    timings, token = start_request_timings(t0=time.perf_counter())
    try:
        assert get_request_timings() is timings
    finally:
        request_timings.reset(token)
    assert get_request_timings() is None
