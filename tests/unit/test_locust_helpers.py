from __future__ import annotations

import pytest

from loadtests.helpers import SSEParser, ZipfQuerySampler, make_query

pytestmark = pytest.mark.unit


def _feed(parser: SSEParser, text: str, now: float) -> None:
    for line in text.split("\n"):
        parser.feed_line(line, now=now)


def test_ttft_uses_first_token_only() -> None:
    p = SSEParser(start=10.0)
    _feed(p, 'event: thread\ndata: {"seq":1}\n', now=10.01)
    _feed(p, 'event: token\ndata: {"text":"a"}\n', now=10.25)
    _feed(p, 'event: token\ndata: {"text":"b"}\n', now=10.50)
    assert p.ttft_ms == pytest.approx(250.0)
    assert p.done is False


def test_done_sets_total_and_comments_are_ignored() -> None:
    p = SSEParser(start=0.0)
    p.feed_line(": ping", now=0.1)
    p.feed_line("", now=0.1)  # blank after a comment must not dispatch anything
    _feed(p, 'event: token\ndata: {"t":1}\n', now=0.2)
    _feed(p, "event: done\ndata: {}\n", now=1.5)
    assert p.done is True
    assert p.total_ms == pytest.approx(1500.0)
    assert p.error is None


def test_error_event_is_recorded() -> None:
    p = SSEParser(start=0.0)
    _feed(p, 'event: error\ndata: {"code":"internal_error"}\n', now=0.3)
    assert p.error == '{"code":"internal_error"}'
    assert p.ttft_ms is None


def test_final_usd_cost() -> None:
    p = SSEParser(start=0.0)
    _feed(p, 'event: final\ndata: {"answer":"x","metrics":{"usd_cost":0.0123}}\n', now=0.4)
    assert p.usd_cost == pytest.approx(0.0123)


def test_final_without_metrics_or_bad_json_has_no_cost() -> None:
    p = SSEParser(start=0.0)
    _feed(p, 'event: final\ndata: {"answer":"x"}\n', now=0.1)
    assert p.usd_cost is None
    _feed(p, "event: final\ndata: not-json\n", now=0.2)
    assert p.usd_cost is None


def test_finish_flushes_unterminated_frame() -> None:
    p = SSEParser(start=0.0)
    p.feed_line("event: done", now=0.5)
    p.feed_line("data: {}", now=0.5)
    assert p.done is False
    p.finish(now=0.6)
    assert p.done is True
    assert p.total_ms == pytest.approx(600.0)


def test_zipf_sampler_is_deterministic() -> None:
    a = ZipfQuerySampler(50, seed=7)
    b = ZipfQuerySampler(50, seed=7)
    c = ZipfQuerySampler(50, seed=8)
    seq_a = [a.sample() for _ in range(200)]
    assert seq_a == [b.sample() for _ in range(200)]
    assert seq_a != [c.sample() for _ in range(200)]


def test_zipf_sampler_is_skewed_and_in_range() -> None:
    sampler = ZipfQuerySampler(50, seed=42, alpha=1.1)
    draws = [sampler.sample() for _ in range(5000)]
    assert min(draws) >= 0 and max(draws) < 50
    counts = [draws.count(i) for i in range(50)]
    assert counts[0] > counts[10] > 0
    assert sum(counts[:5]) > sum(counts[-25:])


def test_zipf_rejects_empty_pool_and_queries_are_distinct() -> None:
    with pytest.raises(ValueError):
        ZipfQuerySampler(0)
    assert len({make_query(i) for i in range(200)}) == 200
