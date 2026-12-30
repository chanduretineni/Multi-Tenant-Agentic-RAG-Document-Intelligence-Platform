from __future__ import annotations

import re

import pytest

from app.retrieval.query_text import MAX_TOKENS, build_or_tsquery

pytestmark = pytest.mark.unit

WHITELISTED = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")


def _tokens(tsq: str) -> list[str]:
    return tsq.split(" | ") if tsq else []


def test_plain_question_becomes_or_query() -> None:
    assert build_or_tsquery("What is the password rotation policy?") == (
        "What | is | the | password | rotation | policy"
    )


def test_policy_ids_keep_their_hyphens() -> None:
    assert build_or_tsquery("POL-SEC-014 password") == "POL-SEC-014 | password"


@pytest.mark.parametrize(
    "evil",
    [
        "'; DROP TABLE chunks; --",
        "a & b | !c (d) e:* f <-> g",
        "x') OR 1=1 --",
        "pass\x00word \n\t tab",
        "\\' OR ''='",
        "<script>alert(1)</script>",
        "ünïcode 日本語 pässword passwörd",
        "foo:*bar baz:A",
    ],
)
def test_injection_strings_yield_only_whitelisted_tokens(evil: str) -> None:
    tsq = build_or_tsquery(evil)
    for token in _tokens(tsq):
        assert WHITELISTED.match(token), token
    for char in "&!():*<>'\"\\;\x00 ":
        assert char not in tsq.replace(" | ", "")


def test_specific_injection_result() -> None:
    assert build_or_tsquery("'; DROP TABLE chunks; --") == "DROP | TABLE | chunks"
    assert build_or_tsquery("a & b | !c (d)") == "a | b | c | d"


def test_unicode_is_dropped_not_transliterated() -> None:
    assert build_or_tsquery("日本語") == ""
    assert build_or_tsquery("naïve café") == "na | ve | caf"


@pytest.mark.parametrize("empty", ["", "   ", "!!! ??? ...", "日本語", "- _ --", "&|!():*"])
def test_empty_or_symbol_only_queries_return_empty_string(empty: str) -> None:
    assert build_or_tsquery(empty) == ""


def test_tokens_are_deduplicated_and_bounded() -> None:
    assert build_or_tsquery("Password password PASSWORD rotation") == "Password | rotation"
    many = " ".join(f"w{i}" for i in range(200))
    assert len(_tokens(build_or_tsquery(many))) == MAX_TOKENS
    long_token = "a" * 500
    assert len(build_or_tsquery(long_token)) == 64


def test_trailing_separators_are_stripped() -> None:
    assert build_or_tsquery("foo- bar_ baz--") == "foo | bar | baz"
