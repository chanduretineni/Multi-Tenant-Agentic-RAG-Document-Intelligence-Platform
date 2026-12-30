from __future__ import annotations

import pytest

from app.retrieval.sql import HYBRID_SQL, SET_SCAN_CONFIG_SQL, VECTOR_ONLY_SQL

pytestmark = pytest.mark.unit

ACL = "tenant_id = :tenant_id AND c.allowed_roles &&"


def _section(sql: str, start: str, end: str | None) -> str:
    begin = sql.index(start)
    return sql[begin : sql.index(end, begin)] if end else sql[begin:]


def test_hybrid_sql_applies_acl_in_both_candidate_ctes_and_final_select() -> None:
    vec = _section(HYBRID_SQL, "WITH vec AS", "fts AS MATERIALIZED")
    fts = _section(HYBRID_SQL, "fts AS MATERIALIZED", "fused AS")
    final = _section(HYBRID_SQL, "SELECT c.id, c.document_id", None)
    for name, part in (("vec", vec), ("fts", fts), ("final", final)):
        assert part.count(ACL) == 1, f"{name} section must contain the ACL predicate once"
    assert HYBRID_SQL.count(ACL) == 3


def test_acl_predicate_precedes_scoring_inside_candidate_ctes() -> None:
    vec = _section(HYBRID_SQL, "WITH vec AS", "fts AS MATERIALIZED")
    fts = _section(HYBRID_SQL, "fts AS MATERIALIZED", "fused AS")
    assert vec.index(ACL) < vec.index("ORDER BY c.embedding <=>")
    assert fts.index(ACL) < fts.index("ORDER BY score DESC\n    LIMIT")


def test_vector_only_sql_applies_acl_in_its_cte_and_final_select() -> None:
    cte = _section(VECTOR_ONLY_SQL, "WITH vec AS", "SELECT c.id, c.document_id")
    final = _section(VECTOR_ONLY_SQL, "SELECT c.id, c.document_id", None)
    assert cte.count(ACL) == 1
    assert final.count(ACL) == 1


@pytest.mark.parametrize("sql", [HYBRID_SQL, VECTOR_ONLY_SQL])
def test_sql_is_parameterized_with_casts_and_no_interpolation(sql: str) -> None:
    assert "CAST(:qvec AS vector)" in sql
    assert "CAST(:roles AS text[])" in sql
    assert ":cand_k" in sql and ":top_n" in sql and ":rrf_k" in sql
    for forbidden in ("{", "}", "%s", "'||", "|| '"):
        assert forbidden not in sql


def test_hybrid_sql_has_materialized_ctes_and_distance_orders_on_raw_operator() -> None:
    assert HYBRID_SQL.count("AS MATERIALIZED") == 2
    assert "ORDER BY c.embedding <=> CAST(:qvec AS vector)" in HYBRID_SQL
    assert "to_tsquery('english', :tsq)" in HYBRID_SQL


def test_scan_config_sql_sets_transaction_local_hnsw_settings() -> None:
    assert "set_config('hnsw.iterative_scan', 'relaxed_order', true)" in SET_SCAN_CONFIG_SQL
    assert "set_config('hnsw.ef_search', :ef, true)" in SET_SCAN_CONFIG_SQL
    assert "set_config('hnsw.max_scan_tuples', :mst, true)" in SET_SCAN_CONFIG_SQL
